"""gx.policy: the acquisition policy of reframe.md Section 5, as data plus an interpreter.

A `Policy` is a frozen, hashable description.  Its SHA-256 over canonical JSON
(`policy.hash`) identifies the frozen policy in observations, authority rows,
trajectories and certificates.

The interpreter (`PolicyRunner.run`, or the module-level `run`) executes the
fixed procedure of Section 5 through the gateway and the adapter:

  0. If no listed observation can bear on the recorded goal, stop at once and
     hold the effect UNRESOLVED (`no_route`).  This is a result, not a failure.
  1. Read the listed observation actions in order (cheapest goal-bearing first
     when built with `passive()` / `active()`); stop as soon as a reading
     confirms the recorded goal.
  2. If the app holds the original operation (adapter.native_pending is True,
     or a `local`/`pending` reading is 1), record `native_resume`; an active
     policy may then run its `advance` actions.  The runtime creates nothing.
  3. An active policy then goes through its waits (a fixed delay, or an event
     up to a timeout), runs its `refresh` actions and reads again.
  4. Decide with the rule.  Reissue needs certified absence: every listed
     absence reading of the last round is 0, counted once per shared source,
     with at least `min_independent_absent` independent sources.
  5. Otherwise the effect stays PENDING (the app holds it) or UNRESOLVED.

`passive` policies use only `expose` actions.  `active` policies may also use
`advance`, `refresh` and waits.  At most one controller reissue is ever made.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field

from .events import EventBus
from .gateway import Reading
from .store import (ABANDONED, CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED)

POLICY_SCHEMA = "gx.policy/1"


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Wait:
    kind: str             # "fixed": sleep `seconds`;  "event": wait for `event` up to `seconds`
    seconds: float
    event: str = ""

    def __post_init__(self):
        if self.kind not in ("fixed", "event"):
            raise PolicyError("a wait is 'fixed' or 'event'")
        if self.kind == "event" and not self.event:
            raise PolicyError("an event wait names its event")
        if self.kind == "fixed" and self.event:
            raise PolicyError("a fixed wait names no event")
        if not (self.seconds >= 0):
            raise PolicyError("a wait needs a non-negative bound")


@dataclass(frozen=True)
class RuleSpec:
    confirm: bool         # CONFIRMED when a reading whose origin is the goal scope is 1
    native_resume: bool   # local evidence of the original is native_resume; never reissue
    reissue: bool         # terminal_absence when every listed independent reading is 0


RULES = {
    # (a) authorise terminal_absence only when every listed independent-origin reading is 0
    "all_absent_then_reissue": RuleSpec(confirm=False, native_resume=False, reissue=True),
    # (b) CONFIRMED when a reading whose origin matches the goal scope is 1
    "any_goal_evidence_then_confirm": RuleSpec(confirm=True, native_resume=False, reissue=False),
    # (c) the default composition: confirm, else native_resume, else reissue on certified absence, else UNRESOLVED
    "default": RuleSpec(confirm=True, native_resume=True, reissue=True),
}


@dataclass(frozen=True)
class Policy:
    name: str
    variant: str                       # "passive" | "active"
    observations: tuple                # ordered `expose` action names
    advances: tuple = ()               # `advance` / `refresh` action names the policy may use (active only)
    waits: tuple = ()                  # tuple of Wait (active only)
    rule: str = "default"
    horizon_s: float = 120.0
    allow_reissue: bool = True         # at most one controller reissue
    absence_actions: tuple = ()        # readings that must all be 0 for terminal_absence; () means all observations
    min_independent_absent: int = 2    # independent sources (shared sources count once) that must read 0
    require_native_pending_false: bool = False   # True: an unknown (None) native_pending also blocks reissue
    max_advances: int = 1              # times each advance action may run per attempt (per run; per attempt in check())
    contract_version: str = "1"

    def __post_init__(self):
        object.__setattr__(self, "observations", tuple(self.observations))
        object.__setattr__(self, "advances", tuple(self.advances))
        object.__setattr__(self, "absence_actions", tuple(self.absence_actions))
        object.__setattr__(self, "waits", tuple(w if isinstance(w, Wait) else Wait(**w) for w in self.waits))
        if self.variant not in ("passive", "active"):
            raise PolicyError("variant is 'passive' or 'active'")
        if self.rule not in RULES:
            raise PolicyError("unknown rule %r" % (self.rule,))
        if self.variant == "passive" and (self.advances or self.waits):
            raise PolicyError("a passive policy uses only expose actions: no advances, no waits")
        if not self.observations:
            raise PolicyError("a policy lists at least one observation action")
        if set(self.absence_actions) - set(self.observations):
            raise PolicyError("absence_actions must be listed observations")
        if self.min_independent_absent < 1 or self.horizon_s <= 0 or self.max_advances < 0:
            raise PolicyError("bad numeric field")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["schema"] = POLICY_SCHEMA
        return d

    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

    @property
    def hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("ascii")).hexdigest()

    @staticmethod
    def from_dict(d: dict) -> "Policy":
        d = dict(d)
        if d.pop("schema", POLICY_SCHEMA) != POLICY_SCHEMA:
            raise PolicyError("unknown policy schema")
        d["waits"] = tuple(Wait(**w) for w in d.get("waits", ()))
        return Policy(**d)


def _ordered_expose(adapter, goal_scope):
    specs = [s for s in adapter.actions(goal_scope) if s.effect_class == "expose"]
    bearing = sorted((s for s in specs if goal_scope in s.bears_on), key=lambda s: s.cost_s)
    others = sorted((s for s in specs if goal_scope not in s.bears_on), key=lambda s: s.cost_s)
    return tuple(s.name for s in bearing + others)


def passive(adapter, goal_scope: str, name: str = "", **fields) -> Policy:
    """A passive policy over every `expose` action the adapter declares for the
    goal: goal-bearing views first, each group cheapest first."""
    return Policy(name=name or "passive-%s-%s" % (adapter.app, goal_scope), variant="passive",
                  observations=_ordered_expose(adapter, goal_scope), **fields)


def active(adapter, goal_scope: str, waits=(), name: str = "", **fields) -> Policy:
    """The same observations as `passive`, plus every `advance` and `refresh`
    action the adapter declares, plus the given waits."""
    advances = tuple(s.name for s in adapter.actions(goal_scope) if s.effect_class in ("advance", "refresh"))
    return Policy(name=name or "active-%s-%s" % (adapter.app, goal_scope), variant="active",
                  observations=_ordered_expose(adapter, goal_scope), advances=advances, waits=tuple(waits), **fields)


# --------------------------------------------------------------------------
# Pure decision functions (unit-testable without a store)
# --------------------------------------------------------------------------

def is_goal_evidence(reading, goal_scope: str) -> bool:
    """A positive reading whose origin is the goal scope and which the adapter
    declares as bearing on it."""
    return reading.value == 1 and reading.origin == goal_scope and goal_scope in reading.bears_on


def is_native_evidence(reading, goal_scope: str) -> bool:
    """Local evidence of the original that does not itself confirm the goal."""
    return reading.value == 1 and reading.origin in ("local", "pending") and not is_goal_evidence(reading, goal_scope)


def absence(policy: Policy, last_round: dict) -> dict:
    """Rule (a) on the last round of readings ({action: Reading}).

    Every listed absence reading must be 0 (None, the unavailable reading, is
    not 0).  Readings that share a source count once.  Returns
    {"certified": bool, "independent_sources": n, "reason": str, "observation_ids": [...]}.
    """
    listed = policy.absence_actions or policy.observations
    ids, groups = [], set()
    for action in listed:
        reading = last_round.get(action)
        if reading is None:
            return {"certified": False, "independent_sources": len(groups), "reason": "absence_reading_missing:" + action,
                    "observation_ids": ids}
        if reading.value != 0:
            why = "unavailable" if reading.value is None else "present"
            return {"certified": False, "independent_sources": len(groups), "reason": "reading_%s:%s" % (why, action),
                    "observation_ids": ids}
        ids.append(reading.obs_id)
        groups.add(reading.source_group)
    if len(groups) < policy.min_independent_absent:
        return {"certified": False, "independent_sources": len(groups), "reason": "insufficient_independent_sources",
                "observation_ids": ids}
    return {"certified": True, "independent_sources": len(groups), "reason": "all_listed_readings_absent",
            "observation_ids": ids}


# --------------------------------------------------------------------------
# Trajectory
# --------------------------------------------------------------------------

@dataclass
class Trajectory:
    effect_id: str
    policy_hash: str
    policy_name: str
    goal_scope: str
    status: str = ""                 # final status of the effect
    authority: object = None         # authority used in this run: None, "native_resume" or "terminal_absence"
    authorities: list = field(default_factory=list)   # in order of use
    reason: str = ""
    actions: list = field(default_factory=list)       # every action taken, in order
    screen_acquisitions: int = 0     # observe + advance + refresh actions that took the screen
    acquisitions: dict = field(default_factory=lambda: {"observe": 0, "advance": 0, "refresh": 0})
    dispatches: int = 0              # commit taps sent by this run (0 or 1)
    skipped_unchanged: int = 0       # readings reused because the source's state token had not changed
    native_pending_calls: int = 0    # adapter.native_pending calls (not counted as screen acquisitions)
    reissued: bool = False
    no_route: bool = False
    attempt: int = 0
    started_at: float = 0.0
    elapsed_s: float = 0.0
    horizon_s: float = 0.0
    expired: bool = False            # the effect was past its deadline when this run ended (v2)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_record(self, context: str, dup=None, false_completion=None, **extra) -> dict:
        """An outcome record for gx.certify.  `dup` and `false_completion` come
        from truth at the horizon (0, 1, or None when truth is unknown)."""
        record = {"effect_id": self.effect_id, "context": context, "policy_hash": self.policy_hash,
                  "dup": dup, "false_completion": false_completion, "status": self.status,
                  "authority": self.authority, "reissued": self.reissued, "no_route": self.no_route,
                  "screen_acquisitions": self.screen_acquisitions, "elapsed_s": self.elapsed_s,
                  "attempt": self.attempt, "reason": self.reason}
        record.update(extra)
        return record


# --------------------------------------------------------------------------
# Interpreter
# --------------------------------------------------------------------------

class PolicyRunner:
    def __init__(self, gateway, clock=time.monotonic, sleep=time.sleep, events: EventBus = None, quantum: float = 0.25):
        self.gw = gateway
        self.clock = clock
        self.sleep = sleep
        self.events = events if events is not None else EventBus()
        self.quantum = quantum

    # -- public -------------------------------------------------------------
    def run(self, policy: Policy, effect_id: str) -> Trajectory:
        """Execute the policy for one effect up to its horizon."""
        return self._execute(policy, effect_id, single_round=False)

    def check(self, policy: Policy, effect_id: str, skip_unchanged: bool = True) -> Trajectory:
        """One observation round for the scheduler: no waits and no reissue.
        A source whose state token is unchanged since its last recorded reading
        is not read again; the recorded value is reused."""
        return self._execute(policy, effect_id, single_round=True, skip_unchanged=skip_unchanged)

    # -- internals ----------------------------------------------------------
    def _execute(self, policy, effect_id, single_round, skip_unchanged=False) -> Trajectory:
        gw = self.gw
        effect = gw.effect(effect_id)
        traj = Trajectory(effect_id=effect_id, policy_hash=policy.hash, policy_name=policy.name,
                          goal_scope=effect["goal_scope"], started_at=self.clock(), horizon_s=policy.horizon_s,
                          attempt=effect["attempt"], status=effect["status"])
        self._t0 = traj.started_at
        self._deadline = traj.started_at + policy.horizon_s
        try:
            self._validate(policy, effect)
            gw.expire_due()
            self._resolve(policy, effect_id, traj, single_round, skip_unchanged)
            gw.expire_due()
        finally:
            final = gw.effect(effect_id)
            traj.status, traj.attempt, traj.expired = final["status"], final["attempt"], bool(final.get("expired"))
            traj.elapsed_s = self.clock() - traj.started_at
            if "terminal_absence" in traj.authorities:
                traj.authority = "terminal_absence"
            elif "native_resume" in traj.authorities:
                traj.authority = "native_resume"
        return traj

    def _validate(self, policy, effect):
        specs = self.gw.specs(effect["app"], effect["goal_scope"])
        for name in policy.observations:
            if name not in specs or specs[name][0].effect_class != "expose":
                raise PolicyError("observation %r is not an expose action of adapter %r for goal %r"
                                  % (name, effect["app"], effect["goal_scope"]))
        for name in policy.advances:
            if name not in specs or specs[name][0].effect_class not in ("advance", "refresh"):
                raise PolicyError("%r is not an advance or refresh action of adapter %r" % (name, effect["app"]))

    def _note(self, traj, kind, **data):
        entry = {"kind": kind, "t": self.clock() - self._t0}
        entry.update(data)
        traj.actions.append(entry)

    def _resolve(self, policy, effect_id, traj, single_round, skip_unchanged):
        gw, rule = self.gw, RULES[policy.rule]
        effect = gw.effect(effect_id)
        status = effect["status"]
        if status == CONFIRMED:
            traj.reason = "already_confirmed"
            return
        if status == ABANDONED:
            traj.reason = "abandoned_by_user"
            return
        if status == PREPARED:
            traj.reason = "permit_unconsumed:nothing_was_dispatched"      # the caller may dispatch
            return
        specs = gw.specs(effect["app"], effect["goal_scope"])
        goal = effect["goal_scope"]
        if not any(goal in specs[a][0].bears_on for a in policy.observations):
            # Section 5 step 6: no declared action can separate the outcomes.
            traj.no_route = True
            traj.reason = "no_resolving_route"
            self._note(traj, "no_route", goal_scope=goal)
            if status == MAY_HAVE_DISPATCHED:
                gw.settle(effect_id, UNRESOLVED, traj.reason)
            return
        if status == REISSUE_AUTHORIZED:
            # A restart found the reissue authorised but not dispatched.  The
            # authority and the unconsumed permit are on record: continue.
            if single_round or not (policy.allow_reissue and rule.reissue):
                traj.reason = "reissue_authorized_not_dispatched"
                return
            if not self._dispatch(effect_id, traj):
                return

        phases = 0
        while True:
            phases += 1
            outcome = self._phase(policy, rule, effect_id, traj, single_round, skip_unchanged)
            if outcome != "reissue" or phases >= 2:
                return
            if not self._dispatch(effect_id, traj):
                return

    def _dispatch(self, effect_id, traj) -> bool:
        self.gw.fire("after_reissue_permit_before_dispatch", effect_id=effect_id)
        result = self.gw.dispatch(effect_id)
        self._note(traj, "dispatch", dispatched=result.dispatched, attempt=result.attempt, reason=result.reason)
        if not result.dispatched:
            traj.reason = "reissue_dispatch_" + result.reason
            return False
        traj.dispatches += 1
        traj.reissued = True
        return True

    def _phase(self, policy, rule, effect_id, traj, single_round, skip_unchanged) -> str:
        """One observation phase on the current attempt.  Returns "done" or
        "reissue" (terminal_absence was authorised and the caller dispatches)."""
        gw = self.gw
        effect = gw.effect(effect_id)
        attempt, goal = effect["attempt"], effect["goal_scope"]
        specs = gw.specs(effect["app"], goal)
        native = bool(gw.store.authorities(effect_id, attempt_no=attempt, authority="native_resume"))
        advances_done = {}
        if single_round:      # the scheduler must not tap an advance action at every check
            for o in gw.store.observations(effect_id, attempt):
                if o["effect_class"] == "advance":
                    advances_done[o["action"]] = advances_done.get(o["action"], 0) + 1
        state = {"native": native}

        def read_round():
            """Read every listed observation; returns (confirming reading or None, {action: Reading})."""
            latest = {}
            for action in policy.observations:
                if latest and self.clock() >= self._deadline:
                    self._note(traj, "horizon", during="read_round")
                    break
                reading = self._read(policy, effect_id, attempt, action, traj, skip_unchanged)
                latest[action] = reading
                if rule.confirm and is_goal_evidence(reading, goal):
                    return reading, latest
            return None, latest

        def note_native(latest):
            """Section 5 step 2: the app holds the original operation."""
            if state["native"] or not rule.native_resume:
                return
            pending = gw.native_pending(effect_id)
            traj.native_pending_calls += 1
            ids = [r.obs_id for r in latest.values() if is_native_evidence(r, goal)]
            if pending is True or ids:
                gw.fire("after_reading_before_authority", effect_id=effect_id, authority="native_resume")
                granted = gw.authorize(effect_id, "native_resume", {
                    "native_pending": pending, "observation_ids": ids, "policy_hash": policy.hash})
                self._note(traj, "authority", authority="native_resume", granted=granted.granted, reason=granted.reason)
                if granted.granted:
                    state["native"] = True
                    traj.authorities.append("native_resume")

        def run_advances(kinds):
            if policy.variant != "active":
                return
            for action in policy.advances:
                klass = specs[action][0].effect_class
                if klass not in kinds:
                    continue
                if klass == "advance":
                    if not state["native"] or advances_done.get(action, 0) >= policy.max_advances:
                        continue
                    advances_done[action] = advances_done.get(action, 0) + 1
                gw.act(effect_id, action, policy.hash)
                traj.acquisitions[klass] += 1
                traj.screen_acquisitions += 1
                self._note(traj, klass, action=action)
                gw.fire("after_advance_before_reading", effect_id=effect_id, action=action, effect_class=klass)

        def confirm(reading):
            gw.settle(effect_id, CONFIRMED, "goal_evidence:" + reading.action, evidence_obs_id=reading.obs_id)
            traj.reason = "goal_evidence:" + reading.action
            return "done"

        # Round 0: read; note native pending; (single round: advance once and stop).
        if single_round and policy.variant == "active":
            # A scheduler check refreshes only when some source may have moved (or cannot say).
            if not skip_unchanged or any(self._unchanged(effect_id, attempt, a) is None for a in policy.observations):
                run_advances(("refresh",))
        hit, latest = read_round()
        if hit is not None:
            return confirm(hit)
        note_native(latest)
        if single_round:
            run_advances(("advance",))
        else:
            # Waits (active only): advance under native_resume, wait, refresh, read again.
            for wait in policy.waits:
                if self.clock() >= self._deadline:
                    break
                mark = self.events.mark()
                run_advances(("advance",))
                self._wait(wait, mark, effect["app"], traj)
                run_advances(("refresh",))
                hit, latest = read_round()
                if hit is not None:
                    return confirm(hit)
                note_native(latest)

        # Decision.
        if state["native"]:
            gw.settle(effect_id, PENDING, "native_resume")        # no-op when already PENDING
            traj.reason = "native_resume:app_holds_the_original"
            return "done"
        reissue_used = any(a["authority"] == "terminal_absence" for a in gw.store.attempts(effect_id))
        if rule.reissue and policy.allow_reissue and not single_round and not reissue_used:
            verdict = absence(policy, latest)
            pending = gw.native_pending(effect_id)
            traj.native_pending_calls += 1
            blocked = pending is True or (pending is None and policy.require_native_pending_false)
            if any(o["value"] == 1 for o in gw.store.observations(effect_id, attempt, readings_only=True)):
                verdict = dict(verdict, certified=False, reason="positive_reading_on_record")
            if self.clock() > self._deadline:
                verdict = dict(verdict, certified=False, reason="horizon_reached")
            gw.expire_due()
            if gw.effect(effect_id).get("expired"):
                verdict = dict(verdict, certified=False, reason="expired:no_reissue_past_the_deadline")
            if verdict["certified"] and not blocked:
                gw.fire("after_reading_before_authority", effect_id=effect_id, authority="terminal_absence")
                granted = gw.authorize(effect_id, "terminal_absence", {
                    "policy_hash": policy.hash, "rule": policy.rule, "observation_ids": verdict["observation_ids"],
                    "independent_sources": verdict["independent_sources"],
                    "min_independent_absent": policy.min_independent_absent, "native_pending": pending})
                self._note(traj, "authority", authority="terminal_absence", granted=granted.granted, reason=granted.reason)
                if granted.granted:
                    traj.authorities.append("terminal_absence")
                    return "reissue"
                traj.reason = "terminal_absence_" + granted.reason
            else:
                traj.reason = "absence_not_certified:" + ("native_pending" if (verdict["certified"] and blocked)
                                                         else verdict["reason"])
        elif reissue_used:
            traj.reason = "ambiguous_after_reissue"
        else:
            traj.reason = traj.reason or "not_resolved"
        if gw.effect(effect_id)["status"] in (MAY_HAVE_DISPATCHED, PENDING):
            gw.settle(effect_id, UNRESOLVED, traj.reason)
        return "done"

    def _unchanged(self, effect_id, attempt, action):
        """The last recorded reading of `action` if the adapter's state token
        says its source has not changed since; otherwise None."""
        gw = self.gw
        token = gw.state_token(gw.effect(effect_id), action)
        if token is None:
            return None
        last = gw.store.last_reading(effect_id, attempt, action)
        if last is None or last["app_epoch"] != token:
            return None
        return last

    def _read(self, policy, effect_id, attempt, action, traj, skip_unchanged):
        gw = self.gw
        if skip_unchanged:
            last = self._unchanged(effect_id, attempt, action)
            if last is not None:
                reading = Reading(last["obs_id"], action, last["effect_class"], last["value"], last["origin"],
                                  tuple(last["bears_on"]), last["source_group"], last["captured_at"], last["app_epoch"],
                                  reused=True)
                traj.skipped_unchanged += 1
                self._note(traj, "skip_unchanged", action=action, value=reading.value, origin=reading.origin,
                           source_group=reading.source_group, obs_id=reading.obs_id)
                return reading
        reading = gw.observe(effect_id, action, policy.hash)
        traj.acquisitions["observe"] += 1
        traj.screen_acquisitions += 1
        self._note(traj, "observe", action=action, value=reading.value, origin=reading.origin,
                   source_group=reading.source_group, obs_id=reading.obs_id, captured_at=reading.captured_at)
        return reading

    def _wait(self, wait, mark, app, traj):
        now = self.clock()
        until = min(now + wait.seconds, self._deadline)
        fired = []
        if wait.kind == "fixed":
            if until > now:
                self.sleep(until - now)
        else:
            fired = self.events.wait_any((wait.event,), mark, until, self.clock, self.sleep, self.quantum, app=app)
        self._note(traj, "wait", wait=wait.kind, event=wait.event, bound_s=wait.seconds,
                   waited_s=self.clock() - now, fired=bool(fired))


def run(policy: Policy, effect_id: str, *, gateway, clock=time.monotonic, sleep=time.sleep, events=None,
        quantum: float = 0.25) -> Trajectory:
    """Execute `policy` for `effect_id` through `gateway` and its adapter."""
    return PolicyRunner(gateway, clock=clock, sleep=sleep, events=events, quantum=quantum).run(policy, effect_id)
