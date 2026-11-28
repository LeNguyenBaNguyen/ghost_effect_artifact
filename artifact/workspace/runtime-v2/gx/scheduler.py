"""gx.scheduler: pending obligations.

One interface, two strategies:

    fixed(interval_s)                 poll every `interval_s` on one global grid
    event_driven(events, backoff)     wake on named events (sync_finished, connectivity_restored,
                                      app_relaunched, ...); after an unresolved check, fall back to a
                                      bounded deadline that backs off

Both strategies:
  * batch: one wake-up checks every due effect of an app in one foreground
    session (an event for an app wakes all of that app's open obligations;
    deadlines within `batch_window_s` of a wake-up are pulled into it);
  * never read a source whose state token (`adapter.state_token`, recorded as
    `app_epoch` with each reading) has not changed since its last recorded
    reading, when the adapter can say so;
  * count wake-ups, checks, foreground sessions and screen acquisitions.

A check is `PolicyRunner.check`: one observation round, no waits and no
reissue.  The scheduler never authorises a new attempt.  Clock and sleep are
injected, so tests run instantly on a simulated clock.
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field

from .events import EventBus
from .policy import Policy, PolicyRunner
from .store import CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, UNRESOLVED


@dataclass(frozen=True)
class Backoff:
    initial_s: float = 5.0
    factor: float = 2.0
    max_s: float = 300.0

    def delay(self, misses: int) -> float:
        return min(self.max_s, self.initial_s * (self.factor ** max(0, misses)))


@dataclass(frozen=True)
class Strategy:
    name: str                 # "fixed" | "event_driven"
    interval_s: float = 0.0
    events: tuple = ()
    backoff: Backoff = Backoff()

    def first_check(self, start: float, now: float) -> float:
        if self.name == "fixed":
            return _next_tick(start, now, self.interval_s)
        return now + self.backoff.delay(0)

    def next_check(self, start: float, now: float, misses: int) -> float:
        if self.name == "fixed":
            return _next_tick(start, now, self.interval_s)
        return now + self.backoff.delay(misses)

    def describe(self) -> dict:
        return {"name": self.name, "interval_s": self.interval_s, "events": list(self.events),
                "backoff": asdict(self.backoff) if self.name == "event_driven" else None}


def _next_tick(start: float, now: float, interval: float) -> float:
    """The next point strictly after `now` on the grid start + k * interval."""
    k = math.floor((now - start) / interval + 1e-9) + 1
    return start + k * interval


def fixed(interval_s: float) -> Strategy:
    if interval_s <= 0:
        raise ValueError("interval must be positive")
    return Strategy("fixed", interval_s=float(interval_s))


def event_driven(events, backoff: Backoff = Backoff()) -> Strategy:
    events = tuple(events)
    if not events:
        raise ValueError("event_driven needs at least one event name")
    return Strategy("event_driven", events=events, backoff=backoff)


@dataclass
class SchedulerReport:
    strategy: dict
    horizon_s: float
    elapsed_s: float = 0.0
    wakeups: int = 0                 # times the scheduler left its wait and checked something
    event_wakeups: int = 0
    deadline_wakeups: int = 0
    checks: int = 0                  # per-effect checks
    foreground_sessions: int = 0     # (wake-up, app) pairs: the app is brought forward once for its batch
    screen_acquisitions: int = 0
    skipped_unchanged: int = 0       # readings not taken because the source's state token was unchanged
    resolved: dict = field(default_factory=dict)      # effect_id -> seconds from scheduler start to CONFIRMED
    unresolved: list = field(default_factory=list)    # effect ids still open at the horizon
    max_batch: int = 0
    expired: list = field(default_factory=list)       # effect ids flagged expired during this run (v2)

    def to_dict(self) -> dict:
        return asdict(self)


class Scheduler:
    def __init__(self, gateway, policy, strategy: Strategy, *, clock=time.monotonic, sleep=time.sleep,
                 events: EventBus = None, batch_window_s: float = 0.0, quantum: float = 0.25, skip_unchanged: bool = True):
        """`policy` is a Policy, or a callable effect_dict -> Policy."""
        self.gw = gateway
        self.policy_for = policy if callable(policy) and not isinstance(policy, Policy) else (lambda effect: policy)
        self.strategy = strategy
        self.clock, self.sleep = clock, sleep
        self.events = events if events is not None else EventBus()
        self.batch_window_s = batch_window_s
        self.quantum = quantum
        self.skip_unchanged = skip_unchanged
        self.runner = PolicyRunner(gateway, clock=clock, sleep=sleep, events=self.events, quantum=quantum)

    def raise_event(self, name: str, app=None, **data) -> int:
        """Convenience for a harness: raise a named signal on the scheduler's bus."""
        return self.events.raise_event(name, app=app, **data)

    def run(self, horizon_s: float) -> SchedulerReport:
        """Serve open obligations until none is left or `horizon_s` has passed."""
        store, strategy = self.gw.store, self.strategy
        start = self.clock()
        end = start + horizon_s
        report = SchedulerReport(strategy=strategy.describe(), horizon_s=horizon_s)
        wake_on = "event" if strategy.name == "event_driven" else "deadline"
        for ob in store.obligations("open"):
            if ob["effect_status"] in (MAY_HAVE_DISPATCHED, PENDING, UNRESOLVED):
                store.update_obligation(ob["logical_id"], next_check=strategy.first_check(start, start), wake_on=wake_on,
                                        events=strategy.events, checks_inc=0, misses=0)
        mark = self.events.mark()
        expired_before = set(store.expired_ids())
        while True:
            self.gw.expire_due()                             # flags what is overdue and notifies; expired effects stay open
            now = self.clock()
            open_obs = [o for o in store.obligations("open")
                        if o["effect_status"] in (MAY_HAVE_DISPATCHED, PENDING, UNRESOLVED)]
            if not open_obs or now >= end:
                break
            deadline = min(min(o["next_check"] for o in open_obs), end)
            effect_deadline = store.next_deadline()          # wake up in time to flag the next expiry
            if effect_deadline is not None:
                deadline = min(deadline, max(effect_deadline, now))
            fired = self.events.wait_any(strategy.events, mark, deadline, self.clock, self.sleep, self.quantum)
            mark = self.events.mark()
            now = self.clock()
            woken_apps = {o["app"] for o in open_obs for e in fired if e.app is None or e.app == o["app"]}
            due = [o for o in open_obs if o["next_check"] <= now or o["app"] in woken_apps]
            if not due:
                continue
            apps = {o["app"] for o in due}
            due_ids = {o["logical_id"] for o in due}
            due += [o for o in open_obs if o["logical_id"] not in due_ids and o["app"] in apps
                    and o["next_check"] <= now + self.batch_window_s]
            report.wakeups += 1
            if fired:
                report.event_wakeups += 1
            else:
                report.deadline_wakeups += 1
            report.max_batch = max(report.max_batch, len(due))
            for app in sorted(apps):
                report.foreground_sessions += 1
                for ob in [o for o in due if o["app"] == app]:
                    effect_id = ob["logical_id"]
                    self.gw.fire("after_wakeup_before_check", effect_id=effect_id)
                    traj = self.runner.check(self.policy_for(self.gw.effect(effect_id)), effect_id,
                                             skip_unchanged=self.skip_unchanged)
                    report.checks += 1
                    report.screen_acquisitions += traj.screen_acquisitions
                    report.skipped_unchanged += traj.skipped_unchanged
                    after = self.clock()
                    self.gw.fire("after_check_before_reschedule", effect_id=effect_id, status=traj.status)
                    if traj.status == CONFIRMED:
                        report.resolved[effect_id] = after - start
                    else:
                        # An event resets the backoff; a deadline check that found nothing extends it.
                        misses = 0 if (fired and ob["app"] in woken_apps) else ob["misses"] + 1
                        store.update_obligation(effect_id, next_check=strategy.next_check(start, after, misses),
                                                wake_on=wake_on, events=strategy.events, misses=misses)
        self.gw.expire_due()
        report.expired = [e for e in store.expired_ids() if e not in expired_before]
        report.elapsed_s = self.clock() - start
        report.unresolved = [o["logical_id"] for o in store.obligations("open")
                             if o["effect_status"] in (MAY_HAVE_DISPATCHED, PENDING, UNRESOLVED)]
        return report
