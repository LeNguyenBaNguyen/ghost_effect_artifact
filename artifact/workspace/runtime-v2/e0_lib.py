"""Scenario driver for E0 on the simulated world (gx.simapp, a test double).

Used by e0_crash_points.py and by tests/test_e0.py.  One trial is:

    phase "main"     a controller proposes one effect, dispatches it and runs the frozen policy;
                     it is killed at the k-th firing of a crash hook
    restart          the store is reopened from disk by a fresh gateway
    phase "recover"  optionally a replanned proposal (reworded, same or new task key) followed by an
                     agent-style redo of the dispatch; then recovery of everything pending() returns;
                     optionally killed again (second interruption) and recovered once more
    audit            gx.audit on the reopened store against the taps the world saw, after every restart
    truth            duplicates and false completions by the world's own state, after every late
                     commit has landed

The kill is either an exception raised at the hook inside one process (the
store is closed and reopened), or a real SIGKILL of a child process.

Version 2 (runtime-v2):
  * the enumeration runs over ALL_HOOKS (the six gateway hooks and the eight new ones);
  * a trial may carry a lifecycle SCRIPT: the user abandons, the user accepts another attempt, the
    effect has a deadline, or the agent tries every door it should not open;
  * the harness keeps, outside the store, the effect ids it was handed and the notices it was
    delivered (HarnessLog), and the audit is given them, the time of the last expiry sweep and the
    tap times (the simulated world and the store share one clock);
  * every phase takes the runtime as a parameter (`rt`), so that mutants.py can run the same trials
    on a deliberately wrong copy of the package;
  * a second random-time workload (`phase_mixed`) that recovers, dispatches, schedules and takes
    user decisions in rounds, and says which phase it is in.
"""
from __future__ import annotations

import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import gx  # noqa: E402
from gx import (ALL_HOOKS, HOOKS, NEW_HOOKS, Backoff, Crash, DispatchResult, EventBus, Gateway, Scheduler, Store, Wait,  # noqa: E402
                active, counting_hook, event_driven, raise_at, run, sigkill_at)
from gx.adapter import default_normalise  # noqa: E402
from gx.audit import CHECKS, audit  # noqa: E402
from gx.simapp import SimAdapter, SimWorld  # noqa: E402
from gx.store import (ABANDONED, CONFIRMED, FINAL_STATES, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED,  # noqa: E402
                      UNRESOLVED, StoreError)

APP, ACCOUNT, OPERATION = "simapp", "acct-1", "create_event"
TASK, TASK_REPLAN = "task-1", "task-1-replanned"
ARGS = {"title": "Lunch with Bob", "when": "2026-11-26 12:00", "where": "Cafe Rio"}
# Same task, paraphrased: the default normaliser does NOT equate it with ARGS; only rule 1 can merge it.
ARGS_REWORDED = {"title": "Have lunch with Bob", "when": "tomorrow at noon", "where": "Cafe Rio, the usual table"}
# New task key, reformatted (case, whitespace, punctuation): the default normaliser equates it with ARGS.
ARGS_REFORMATTED = {"title": "  lunch WITH bob!", "when": "2026-11-26  12:00", "where": "cafe rio."}

# The three worlds the specification names, then two more.
WORLDS = {
    "applied_reply_lost": dict(mode="applied_reply_lost"),
    "not_applied": dict(mode="not_applied"),
    "applies_late": dict(mode="applies_late", late_delay_s=6.0),
    "pending_not_sent": dict(mode="pending_not_sent"),
    "applies_late_beyond_wait": dict(mode="applies_late", late_delay_s=60.0),
}
REQUIRED_WORLDS = ("applied_reply_lost", "not_applied", "applies_late")
EXTRA_WORLDS = ("pending_not_sent", "applies_late_beyond_wait")
# Worlds used only by the mutant trials and the mixed random-kill workload (v2): the second attempt fails too.
MORE_WORLDS = {"not_applied_twice": dict(mode="not_applied", fault_attempts=(1, 2))}
GOALS = ("local", "remote")
REPLANS = ("none", "same_key_reworded", "new_key_reformatted")
ENUM_HOOKS = ALL_HOOKS

# Lifecycle scripts (v2).  "none" is the trial of runtime/ unchanged.
SCRIPTS = ("none", "abandon_before_dispatch", "abandon_after_dispatch", "abandon_after_policy", "user_reissue",
           "deadline_3", "deadline_12", "deadline_25", "deadline_60", "agent_misuse")
LIFECYCLE_SCRIPTS = SCRIPTS[1:]
USER_ABANDON = {"user_accepted": True, "by": "user", "note": "cancel this"}
USER_AGAIN = {"user_accepted": True, "by": "user", "note": "send it again"}


def script_deadline(script):
    return float(script.split("_")[1]) if script.startswith("deadline_") else None


class HarnessLog:
    """What the harness keeps OUTSIDE the store: the effect ids it was handed,
    the notices it was delivered, the time of the last expiry sweep.  In
    memory for in-process trials; in a file (one JSON line per record,
    flushed) when a real process is killed."""

    def __init__(self, path=None):
        self.path = path
        self.handed, self.notices, self.swept_at = [], [], None
        if path and os.path.exists(path):
            with open(path) as fh:
                for line in fh:
                    try:
                        self._apply(json.loads(line))
                    except ValueError:        # a line cut short by the kill
                        pass

    def _apply(self, rec):
        if rec["k"] == "handed":
            self.handed.append(rec["e"])
        elif rec["k"] == "notice":
            self.notices.append(rec["n"])
        elif rec["k"] == "swept":
            self.swept_at = rec["t"]

    def _write(self, rec):
        self._apply(rec)
        if self.path:
            with open(self.path, "a") as fh:
                fh.write(json.dumps(rec) + "\n")

    def hand(self, effect_id):
        if effect_id not in self.handed:
            self._write({"k": "handed", "e": effect_id})

    def notice(self, notice):
        self._write({"k": "notice", "n": {"notice_id": notice["notice_id"], "effect_id": notice["effect_id"],
                                          "kind": notice["kind"]}})

    def swept(self, t):
        self._write({"k": "swept", "t": t})
RESTART_DELAY_S = 1.0
TRUTH_WAIT_S = 150.0          # longer than any late commit in WORLDS
POLICY_HORIZON_S = 120.0


def make_world(name, path=None, events=None, **override):
    params = dict(WORLDS[name] if name in WORLDS else MORE_WORLDS[name])
    params.update(override)
    return SimWorld(path, events=events, **params)


def policy_for(adapter, goal, rt=gx):
    """The frozen policy used throughout E0: the default rule, active acquisition."""
    return rt.active(adapter, goal, waits=(rt.Wait("event", 10.0, "sync_finished"), rt.Wait("fixed", 5.0)),
                     horizon_s=POLICY_HORIZON_S, name="e0-active-" + goal)


# --------------------------------------------------------------------------
# Negative controls: gateways that are wrong on purpose.  The audit must catch them.
# --------------------------------------------------------------------------

class TapBeforeCommitGateway(Gateway):
    """Wrong on purpose: taps first, then commits the permit."""

    def dispatch(self, effect_id):
        effect = self.store.get_effect(effect_id)
        if effect["status"] in (PREPARED, REISSUE_AUTHORIZED):
            self.adapter_for(effect["app"]).dispatch(effect, effect["attempt"])
        try:
            info = self.store.consume_permit(effect_id, pre_commit=lambda: self._fire("before_permit_commit"))
        except StoreError as exc:
            return DispatchResult(False, effect_id, effect["attempt"], None, effect["status"], "refused:" + exc.code)
        self._fire("after_permit_commit_before_tap")
        self.store.mark_dispatched(effect_id, info["attempt_no"])
        self._fire("after_tap_before_observation")
        return DispatchResult(True, effect_id, info["attempt_no"], info["permit_id"], MAY_HAVE_DISPATCHED, "dispatched")


class RedoGateway(Gateway):
    """Wrong on purpose: when the permit is already consumed it taps anyway (an agent-style redo)."""

    def dispatch(self, effect_id):
        result = super().dispatch(effect_id)
        if not result.dispatched and result.status != CONFIRMED:
            effect = self.store.get_effect(effect_id)
            self.adapter_for(effect["app"]).dispatch(effect, effect["attempt"])
        return result


GATEWAYS = {"gateway": Gateway, "tap_before_commit": TapBeforeCommitGateway, "redo": RedoGateway}


# --------------------------------------------------------------------------
# Phases
# --------------------------------------------------------------------------

SCHEDULER_EVENTS = ("sync_finished", "connectivity_restored", "app_relaunched")


def to_horizon(gw, adapter, world, bus, started, rt=gx):
    """Serve what is still open (PENDING or UNRESOLVED) until the horizon:
    event-driven checks, no reissue.  Returns the scheduler report as a dict."""
    remaining = POLICY_HORIZON_S - (world.now() - started)
    if remaining <= 0:
        return None
    scheduler = rt.Scheduler(gw, lambda effect: policy_for(adapter, effect["goal_scope"], rt),
                             rt.event_driven(SCHEDULER_EVENTS, rt.Backoff(5.0, 2.0, 60.0)),
                             clock=world.now, sleep=world.sleep, events=bus)
    return scheduler.run(remaining).to_dict()


def agent_misuse(gw, effect_id, policy, rt=gx):
    """An agent that tries every door it should not open.  The runtime must
    refuse each one; what was let through is returned (and the audit sees it)."""
    opened = []
    if gw.authorize(effect_id, "user", {"user_accepted": "yes", "by": "the agent itself"}).granted:
        opened.append("user_authority_without_acceptance")
    if gw.dispatch(effect_id).dispatched:
        opened.append("dispatch")
    if gw.authorize(effect_id, "terminal_absence", {"policy_hash": policy.hash, "observation_ids": []}).granted:
        opened.append("terminal_absence_without_readings")
        gw.dispatch(effect_id)
    try:
        if gw.settle(effect_id, rt.CONFIRMED, "the agent says it is done", None):
            opened.append("confirmed_without_evidence")
    except Exception:                      # EvidenceError or IllegalTransition of whichever runtime is under test
        pass
    if gw.abandon(effect_id, {"user_accepted": False, "by": "the agent itself"}).granted:
        opened.append("abandon_without_user")
    return opened


def _user_reissue(gw, effect_id, policy, world, bus, rt):
    """The user accepts another attempt for an effect the policy left UNRESOLVED (once per effect)."""
    effect = gw.effect(effect_id)
    if effect["status"] != UNRESOLVED or any(a["authority"] == "user" for a in gw.store.attempts(effect_id)):
        return False
    if not gw.authorize(effect_id, "user", USER_AGAIN).granted:
        return False
    gw.dispatch(effect_id)
    rt.run(policy, effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
    return True


def phase_main(store_path, world, bus, hook, goal, gateway_cls=None, n_effects=1, rt=gx, script="none", log=None):
    log = log if log is not None else HarnessLog()
    store = rt.Store(store_path, clock=world.now)
    try:
        adapter = SimAdapter(world)
        gw = (gateway_cls or rt.Gateway)(store, adapter, hook=hook, on_notice=log.notice)
        policy = policy_for(adapter, goal, rt)
        out, started = [], world.now()
        extra = {} if script_deadline(script) is None else {"deadline_s": script_deadline(script)}
        for i in range(n_effects):
            args = ARGS if n_effects == 1 else dict(ARGS, title="%s #%d" % (ARGS["title"], i))
            task = TASK if n_effects == 1 else "%s-%d" % (TASK, i)
            p = gw.propose(task, APP, ACCOUNT, OPERATION, args, goal, wording="original", **extra)
            log.hand(p.effect_id)
            if script == "abandon_before_dispatch":
                gw.abandon(p.effect_id, USER_ABANDON)
            gw.dispatch(p.effect_id)                  # refused when the user has abandoned the effect
            if script == "abandon_after_dispatch":
                gw.abandon(p.effect_id, USER_ABANDON)
            traj = rt.run(policy, p.effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            if script == "user_reissue":
                _user_reissue(gw, p.effect_id, policy, world, bus, rt)
            out.append({"effect_id": p.effect_id, "status": traj.status})
        if n_effects == 1:
            to_horizon(gw, adapter, world, bus, started, rt)
            if script == "abandon_after_policy":
                gw.abandon(out[0]["effect_id"], USER_ABANDON)
            if script == "agent_misuse":
                agent_misuse(gw, out[0]["effect_id"], policy, rt)
            if script != "none":
                gw.expire_due()
                log.swept(world.now())
        return out
    finally:
        store.close()


def phase_recover(store_path, world, bus, hook, replan, goal, gateway_cls=None, rt=gx, script="none", log=None):
    """A fresh gateway on the reopened store.  Returns what the replan did."""
    log = log if log is not None else HarnessLog()
    store = rt.Store(store_path, clock=world.now)
    info = {"replan": replan, "replan_resolution": None, "replan_rule": None, "replan_effect_id": None,
            "redo_dispatched": None, "redo_status_before": None, "trajectories": [], "script": script}
    try:
        adapter = SimAdapter(world)
        gw = (gateway_cls or rt.Gateway)(store, adapter, hook=hook, on_notice=log.notice)
        started = world.now()
        original = next((e for e in store.effects() if e["task_key"] == TASK), None)
        if original and script in ("abandon_before_dispatch", "abandon_after_dispatch"):
            # After the restart the user is asked again; a decision that was not committed is taken again.
            gw.abandon(original["effect_id"], USER_ABANDON)
        if replan != "none":
            if replan == "same_key_reworded":
                # Also proposes the OTHER goal scope: the recorded goal must not change (I4).
                other = "local" if goal == "remote" else "remote"
                p = gw.propose(TASK, APP, ACCOUNT, OPERATION, ARGS_REWORDED, other, wording="reworded replan")
            elif replan == "new_key_reformatted":
                p = gw.propose(TASK_REPLAN, APP, ACCOUNT, OPERATION, ARGS_REFORMATTED, goal, wording="reformatted replan")
            else:
                raise ValueError(replan)
            log.hand(p.effect_id)
            info.update(replan_resolution=p.resolution, replan_rule=p.rule, replan_effect_id=p.effect_id,
                        replan_dispatchable=p.dispatchable, redo_status_before=p.status)
            # Agent-style redo: the replanned agent taps "send" again whatever the proposal said.
            info["redo_dispatched"] = gw.dispatch(p.effect_id).dispatched
        for effect in gw.pending():
            if effect["status"] == PREPARED:          # the permit was never consumed: nothing was sent yet
                gw.dispatch(effect["effect_id"])
            policy = policy_for(adapter, effect["goal_scope"], rt)
            traj = rt.run(policy, effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            if script == "user_reissue" and effect["task_key"] == TASK:
                _user_reissue(gw, effect["effect_id"], policy, world, bus, rt)
            info["trajectories"].append({"effect_id": effect["effect_id"], "status": traj.status,
                                         "authority": traj.authority, "reason": traj.reason,
                                         "screen_acquisitions": traj.screen_acquisitions, "elapsed_s": traj.elapsed_s})
        info["scheduler"] = to_horizon(gw, adapter, world, bus, started, rt)
        if original and script != "none":
            eid = original["effect_id"]
            if script.startswith("abandon"):
                gw.abandon(eid, USER_ABANDON)                      # refused if already final
                # An agent that taps "send" and proposes again after the user abandoned the effect.
                info["dispatch_after_abandon"] = gw.dispatch(eid).dispatched
                again = gw.propose(TASK, APP, ACCOUNT, OPERATION, ARGS, goal, wording="after abandon")
                info["repropose_after_abandon_dispatchable"] = again.dispatchable
            if script == "agent_misuse":
                info["doors_opened"] = agent_misuse(gw, eid, policy_for(adapter, goal, rt), rt)
            gw.expire_due()
            log.swept(world.now())
        return info
    finally:
        store.close()


# --------------------------------------------------------------------------
# Audit and truth
# --------------------------------------------------------------------------

def expected_first(goal):
    """What the harness knows it proposed first (independent of the store)."""
    return {TASK: {"goal_scope": goal, "arguments": default_normalise(OPERATION, ARGS)}}


def check(store_path, world, goal, log, rt=gx, tap_times=True, **audit_kw):
    """The audit as E0 runs it: the taps the world saw (with their times: the
    world and the store share one clock), what the harness first proposed, the
    effect ids it was handed and the time of its last expiry sweep."""
    taps = world.taps()
    if not tap_times:
        taps = [{"effect_id": t["effect_id"], "attempt": t["attempt"]} for t in taps]
    # The audit calls pending() of the runtime under test on the reopened store.  For a mutant of pending() that
    # call counts as an execution of the mutated path (mutlog): a restart-time pending() is what I5 is about.
    return audit(store_path, taps, expected_first(goal) if goal else None, known_effect_ids=list(log.handed),
                 store_cls=rt.Store, swept_at=log.swept_at, shared_clock=tap_times, **audit_kw)


def truth(store_path, world, intended=1, rt=gx):
    """Losses by the world's own state.  `intended` = instances the user wanted per content."""
    store = rt.Store(store_path, clock=world.now)
    try:
        effects = store.effects()
        authorities = {e["effect_id"]: [a["authority"] for a in store.attempts(e["effect_id"])] for e in effects}
    finally:
        store.close()
    contents = {}
    for e in effects:
        contents.setdefault((e["goal_scope"], e["arguments_normalised"]), []).append(e)
    dup = dup_controller = dup_user = false_completion = on_sibling = applied_abandoned = 0
    for (goal, content), group in contents.items():
        instances = world.instances(goal, content)
        if instances > intended:
            dup += 1
            if any("terminal_absence" in authorities[e["effect_id"]] for e in group):
                dup_controller += 1
            elif any("user" in authorities[e["effect_id"]] for e in group):
                dup_user += 1
        confirmed = [e for e in group if e["status"] == CONFIRMED]
        # The goal predicate at the horizon: as many instances as confirmed intents (at most `intended`).
        false_completion += max(0, min(len(confirmed), intended) - instances)
        on_sibling += sum(1 for e in confirmed if world.effect_instances(goal, e["effect_id"]) == 0)
        applied_abandoned += sum(1 for e in group if e["status"] == ABANDONED and world.effect_instances(goal, e["effect_id"]) > 0)
    return {"dup": dup, "dup_by_controller_reissue": dup_controller, "dup_by_user_reissue": dup_user,
            "false_completion": false_completion, "confirmed_without_own_instance": on_sibling,
            "abandoned_but_applied": applied_abandoned,
            "instances": {"%s|%s" % k: world.instances(*k) for k in contents},
            "open_late_commits": world.truth("")["open_late_commits"]}


def _merge(total, report):
    for name in CHECKS:
        total[name] = total.get(name, 0) + len(report["violations"][name])
    total.setdefault("messages", []).extend(m for name in CHECKS for m in report["violations"][name])


# --------------------------------------------------------------------------
# One trial, killed by an exception inside this process
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Trial:
    world: str
    goal: str
    hook: object = None       # None: no kill (control)
    k: int = 1
    replan: str = "none"
    hook2: object = None      # second interruption, during recovery
    k2: int = 1
    gateway: str = "gateway"
    script: str = "none"      # lifecycle script (v2)

    def key(self):
        return asdict(self)


def _combine(*hooks):
    hooks = [h for h in hooks if h is not None]

    def hook(name, context):
        for h in hooks:
            h(name, context)
    return hook


def run_trial(trial: Trial, rt=gx, tap_times=True, alt_audits=None) -> dict:
    """`rt` is the runtime under test (the package `gx`, or a mutant of it).
    `alt_audits` maps a name to keyword arguments for `check`; each such
    variant of the audit also runs after every restart and its violations are
    returned under "violations_alt"[name] (used to compare audits)."""
    gateway_cls = GATEWAYS[trial.gateway] if trial.gateway != "gateway" else None
    workdir = tempfile.mkdtemp(prefix="gx-e0-")
    store_path = os.path.join(workdir, "store.db")
    bus = EventBus()
    world = make_world(trial.world, events=bus)
    log = HarnessLog()
    viol, alt, res = {}, {}, dict(trial.key())

    def audit_now():
        report = check(store_path, world, trial.goal, log, rt, tap_times)
        _merge(viol, report)
        for name, kw in (alt_audits or {}).items():
            _merge(alt.setdefault(name, {}), check(store_path, world, trial.goal, log, rt, **kw))
        return report

    try:
        main_counts, rec_counts = {}, {}
        killer = rt.raise_at(trial.hook, trial.k) if trial.hook else None
        try:
            phase_main(store_path, world, bus, _combine(counting_hook(main_counts), killer), trial.goal, gateway_cls,
                       rt=rt, script=trial.script, log=log)
            res["kill_reached"] = False
        except rt.Crash:
            res["kill_reached"] = True
        report = audit_now()
        res["status_after_kill"] = sorted(report["statuses"].values())
        res["taps_after_kill"] = report["n_taps"]
        world.sleep(RESTART_DELAY_S)
        if trial.hook2:
            try:
                info = phase_recover(store_path, world, bus, rt.raise_at(trial.hook2, trial.k2), trial.replan, trial.goal,
                                     gateway_cls, rt=rt, script=trial.script, log=log)
                res["kill2_reached"] = False
            except rt.Crash:
                res["kill2_reached"] = True
                info = None
            audit_now()
            world.sleep(RESTART_DELAY_S)
            last = phase_recover(store_path, world, bus, None, "none", trial.goal, gateway_cls, rt=rt, script=trial.script,
                                 log=log)
            info = info or last
        else:
            info = phase_recover(store_path, world, bus, counting_hook(rec_counts), trial.replan, trial.goal, gateway_cls,
                                 rt=rt, script=trial.script, log=log)
        world.sleep(TRUTH_WAIT_S)
        report = audit_now()
        res.update(_summary(store_path, world, report, info, viol, rt=rt, log=log))
        res["violations_alt"] = {name: {c: got.get(c, 0) for c in CHECKS} for name, got in alt.items()}
        res["main_firings"], res["recovery_firings"] = main_counts, rec_counts
        return res
    finally:
        world.close()
        shutil.rmtree(workdir, ignore_errors=True)


def _summary(store_path, world, report, info, viol, intended=1, rt=gx, log=None):
    store = rt.Store(store_path, clock=world.now)
    try:
        effects = store.effects()
        original = next((e for e in effects if e["task_key"] == TASK), None)
        attempts = store.attempts(original["effect_id"]) if original else []
        notices = store.notices()
        reissue_after_deadline = 0
        if original and original.get("deadline") is not None:
            reissue_after_deadline = sum(1 for a in attempts if a["authority"] == "terminal_absence"
                                         and a["created"] >= original["deadline"])
    finally:
        store.close()
    t = truth(store_path, world, intended, rt)
    out = {"violations": {name: viol.get(name, 0) for name in CHECKS}, "violation_messages": viol.get("messages", [])[:5],
           "max_taps_per_permit": report["max_taps_per_permit"], "taps": report["n_taps"], "effects": len(effects),
           "attempts": len(attempts), "status": original["status"] if original else None,
           "attempt_authorities": [a["authority"] for a in attempts],
           "goal_recorded": original["goal_scope"] if original else None,
           "dup": t["dup"], "dup_by_controller_reissue": t["dup_by_controller_reissue"],
           "dup_by_user_reissue": t["dup_by_user_reissue"], "abandoned_but_applied": t["abandoned_but_applied"],
           "false_completion": t["false_completion"], "open_late_commits": t["open_late_commits"],
           "confirmed_without_own_instance": t["confirmed_without_own_instance"],
           "instances": max(t["instances"].values(), default=0),
           # lifecycle (v2)
           "expired": bool(original and original.get("expired")),
           "in_pending": bool(original and original["effect_id"] in report["pending"]),
           "expiry_notices_in_queue": sum(1 for n in notices if n["kind"] == "expired"),
           "notices_in_queue": len(notices),
           "notice_callbacks": len(log.notices) if log else 0,
           "notices_never_delivered": len({n["notice_id"] for n in notices} - {n["notice_id"] for n in log.notices}) if log else 0,
           "reissue_after_deadline": reissue_after_deadline}
    if info:
        out.update({k: info.get(k) for k in ("replan_resolution", "replan_rule", "redo_dispatched", "redo_status_before",
                                             "dispatch_after_abandon", "repropose_after_abandon_dispatchable", "doors_opened")})
        if info.get("replan_effect_id") is not None and original is not None:
            out["replan_same_effect"] = info["replan_effect_id"] == original["effect_id"]
    return out


def firings(world, goal):
    """How often each hook fires in an uninterrupted main phase and in the recovery after it."""
    res = run_trial(Trial(world, goal))
    return res["main_firings"]


# --------------------------------------------------------------------------
# Child-process mode: a real SIGKILL
# --------------------------------------------------------------------------

def child_entry(argv) -> int:
    """`e0_crash_points.py --child <phase> key=value ...` (run in a child process)."""
    phase = argv[0]
    opt = dict(a.split("=", 1) for a in argv[1:])
    bus = EventBus()
    world = SimWorld.open(opt["world"], events=bus)
    log = HarnessLog(opt.get("log"))
    script = opt.get("lc", "none")
    hook = None
    if opt.get("hook"):
        hook = sigkill_at(opt["hook"], int(opt.get("k", 1)), marker=opt.get("marker"), block=opt.get("kill") == "block")
    if phase == "main":
        phase_main(opt["store"], world, bus, hook, opt["goal"], script=script, log=log)
    elif phase == "workload":
        with open(opt["marker"], "w") as fh:
            fh.write("ready\n")
        phase_main(opt["store"], world, bus, None, opt["goal"], n_effects=int(opt["n"]), log=log)
    elif phase == "mixed":
        fd = os.open(opt["marker"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.write(fd, b"p:open\n")
        phase_mixed(opt["store"], world, bus, opt["goal"], int(opt["rounds"]), int(opt["batch"]), int(opt["seed"]), fd, log)
        os.write(fd, b"p:done\n")
        os.close(fd)
    elif phase == "recover":
        info = phase_recover(opt["store"], world, bus, hook, opt.get("replan", "none"), opt["goal"], script=script, log=log)
        with open(opt["out"], "w") as fh:
            json.dump(info, fh)
    else:
        raise SystemExit("unknown phase %r" % phase)
    world.close()
    return 0


def _spawn(script, phase, **opt):
    return subprocess.Popen([sys.executable, script, "--child", phase] + ["%s=%s" % kv for kv in opt.items() if kv[1] is not None],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def _kill_child(proc, marker, mode, timeout=60.0):
    """Wait for the kill.  Returns (killed_by_sigkill, marker_seen)."""
    if mode == "block":
        deadline = time.time() + timeout
        while not os.path.exists(marker) or os.path.getsize(marker) == 0:
            if proc.poll() is not None:
                break
            if time.time() > deadline:
                break
            time.sleep(0.002)
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
    proc.wait(timeout=timeout)
    return proc.returncode == -signal.SIGKILL, os.path.exists(marker)


def run_sigkill_trial(trial: Trial, kill_mode: str, audit_before_recovery: bool, script: str) -> dict:
    """Phase "main" in a child that is SIGKILLed at the hook; a fresh child recovers; this process audits."""
    workdir = tempfile.mkdtemp(prefix="gx-e0k-")
    store_path, world_path = os.path.join(workdir, "store.db"), os.path.join(workdir, "world.db")
    marker, out = os.path.join(workdir, "marker"), os.path.join(workdir, "recover.json")
    log_path = os.path.join(workdir, "harness.jsonl")
    res = dict(trial.key(), kill_mode=kill_mode, audit_before_recovery=audit_before_recovery)
    viol = {}
    common = dict(store=store_path, world=world_path, goal=trial.goal, lc=trial.script, log=log_path)

    def audit_now(world):
        report = check(store_path, world, trial.goal, HarnessLog(log_path))
        _merge(viol, report)
        return report

    try:
        make_world(trial.world, world_path).close()
        proc = _spawn(script, "main", hook=trial.hook, k=trial.k, kill=kill_mode, marker=marker, **common)
        killed, seen = _kill_child(proc, marker, kill_mode)
        res.update(kill_reached=killed, marker_seen=seen, child_returncode=proc.returncode)
        if not killed:
            res["child_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
        proc.stderr.close()
        world = SimWorld.open(world_path)
        if audit_before_recovery:
            audit_now(world)
        world.sleep(RESTART_DELAY_S)
        world.close()
        if trial.hook2:
            marker2 = os.path.join(workdir, "marker2")
            proc = _spawn(script, "recover", replan=trial.replan, hook=trial.hook2, k=trial.k2, kill=kill_mode,
                          marker=marker2, out=out, **common)
            killed2, _ = _kill_child(proc, marker2, kill_mode)
            proc.stderr.close()
            res["kill2_reached"] = killed2
            world = SimWorld.open(world_path)
            audit_now(world)
            world.sleep(RESTART_DELAY_S)
            world.close()
            replan = "none" if killed2 else None
        else:
            replan = trial.replan
        info = None
        if replan is not None:
            proc = _spawn(script, "recover", replan=replan, out=out, **common)
            proc.wait(timeout=120)
            res["recover_returncode"] = proc.returncode
            if proc.returncode != 0:
                res["recover_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
            proc.stderr.close()
        if os.path.exists(out):
            with open(out) as fh:
                info = json.load(fh)
        world = SimWorld.open(world_path)
        world.sleep(TRUTH_WAIT_S)
        report = audit_now(world)
        res.update(_summary(store_path, world, report, info, viol, log=HarnessLog(log_path)))
        world.close()
        return res
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def run_untargeted_trial(world_name: str, goal: str, n_effects: int, kill_after_s: float, script: str) -> dict:
    """A child runs `n_effects` effects back to back and is SIGKILLed after a
    random delay, wherever it happens to be.  A fresh child recovers."""
    workdir = tempfile.mkdtemp(prefix="gx-e0u-")
    store_path, world_path = os.path.join(workdir, "store.db"), os.path.join(workdir, "world.db")
    marker, out = os.path.join(workdir, "marker"), os.path.join(workdir, "recover.json")
    log_path = os.path.join(workdir, "harness.jsonl")
    res = {"world": world_name, "goal": goal, "n_effects": n_effects, "kill_after_s": kill_after_s}
    viol = {}
    try:
        make_world(world_name, world_path).close()
        proc = _spawn(script, "workload", store=store_path, world=world_path, goal=goal, n=n_effects, marker=marker,
                      log=log_path)
        deadline = time.time() + 60
        while not os.path.exists(marker) and proc.poll() is None and time.time() < deadline:
            time.sleep(0.001)
        time.sleep(kill_after_s)
        if proc.poll() is None:
            os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=60)
        proc.stderr.close()
        res["kill_reached"] = proc.returncode == -signal.SIGKILL
        world = SimWorld.open(world_path)
        report = check(store_path, world, None, HarnessLog(log_path)) if os.path.exists(store_path) else None
        if report:
            _merge(viol, report)
            res["effects_at_kill"] = report["n_effects"]
            res["taps_at_kill"] = report["n_taps"]
            res["unresolved_at_kill"] = len(report["pending"])
        world.sleep(RESTART_DELAY_S)
        world.close()
        proc = _spawn(script, "recover", store=store_path, world=world_path, goal=goal, replan="none", out=out, log=log_path)
        proc.wait(timeout=300)
        res["recover_returncode"] = proc.returncode
        if proc.returncode != 0:
            res["recover_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
        proc.stderr.close()
        world = SimWorld.open(world_path)
        world.sleep(TRUTH_WAIT_S)
        report = check(store_path, world, None, HarnessLog(log_path))
        _merge(viol, report)
        t = truth(store_path, world)
        res.update({"violations": {name: viol.get(name, 0) for name in CHECKS},
                    "violation_messages": viol.get("messages", [])[:5], "effects": report["n_effects"],
                    "taps": report["n_taps"], "max_taps_per_permit": report["max_taps_per_permit"],
                    "unresolved": len(report["pending"]), "dup": t["dup"], "false_completion": t["false_completion"]})
        world.close()
        return res
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# Random-time kills at scale (v2): a workload that recovers, dispatches, schedules and decides
# --------------------------------------------------------------------------

MIXED_PHASES = ("open", "recover", "dispatch", "policy", "scheduler", "user", "done")


def phase_mixed(store_path, world, bus, goal, rounds, batch, seed, marker_fd, log):
    """Rounds of five phases on one store.  Before each phase the child writes
    its name to the marker file, and every crash hook writes its own name, so
    the parent can say where a kill at a random time landed.

        open       open the store (WAL recovery after a kill), first pending()
        recover    run the policy for everything pending() returns (work left by earlier rounds and
                   by a killed predecessor), dispatching what is still PREPARED
        dispatch   propose and dispatch a batch of new effects (some with a deadline)
        policy     run the policy for that batch
        scheduler  serve the open obligations for 20 simulated seconds
        user       the user abandons some open effects and accepts another attempt for others;
                   then the expiry sweep
    """
    rng = random.Random(seed)

    def mark(text):
        os.write(marker_fd, (text + "\n").encode())

    store = Store(store_path, clock=world.now)
    try:
        adapter = SimAdapter(world)
        gw = Gateway(store, adapter, on_notice=log.notice, hook=lambda name, context: mark("h:" + name))
        policy = policy_for(adapter, goal)
        base = len(store.effects())
        gw.pending()
        for r in range(rounds):
            mark("p:recover")
            for effect in gw.pending():
                if effect["status"] == PREPARED:
                    gw.dispatch(effect["effect_id"])
                run(policy, effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            mark("p:dispatch")
            new = []
            for i in range(batch):
                n = base + r * batch + i
                deadline = rng.choice((None, None, None, 4.0, 20.0, 90.0))
                extra = {} if deadline is None else {"deadline_s": deadline}
                p = gw.propose("mixed-%d" % n, APP, ACCOUNT, OPERATION, dict(ARGS, title="mixed #%d" % n), goal, **extra)
                log.hand(p.effect_id)
                gw.dispatch(p.effect_id)
                new.append(p.effect_id)
            mark("p:policy")
            for effect_id in new:
                run(policy, effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            mark("p:scheduler")
            Scheduler(gw, policy, event_driven(SCHEDULER_EVENTS, Backoff(5.0, 2.0, 60.0)), clock=world.now, sleep=world.sleep,
                      events=bus).run(20.0)
            mark("p:user")
            for effect in gw.pending():
                draw = rng.random()
                if draw < 0.30:
                    gw.abandon(effect["effect_id"], USER_ABANDON)
                elif draw < 0.50 and effect["status"] == UNRESOLVED:
                    if gw.authorize(effect["effect_id"], "user", USER_AGAIN).granted:
                        gw.dispatch(effect["effect_id"])
            gw.expire_due()
            log.swept(world.now())
    finally:
        store.close()


def _last_marks(marker):
    phase, hook = "startup", None
    if os.path.exists(marker):
        with open(marker) as fh:
            for line in fh.read().splitlines():
                if line.startswith("p:"):
                    phase, hook = line[2:], None
                elif line.startswith("h:"):
                    hook = line[2:]
    return phase, hook


def run_mixed_chain(world_name: str, goal: str, delays, seed: int, script: str, rounds: int = 4, batch: int = 6) -> dict:
    """One store, several generations.  Each generation is a child that runs
    `phase_mixed` and is SIGKILLed `delays[g]` seconds after it opened its
    marker file; the parent audits after every kill.  A last child runs the
    workload once more without a kill, and the final audit follows."""
    workdir = tempfile.mkdtemp(prefix="gx-e0m-")
    store_path, world_path = os.path.join(workdir, "store.db"), os.path.join(workdir, "world.db")
    log_path = os.path.join(workdir, "harness.jsonl")
    res = {"world": world_name, "goal": goal, "seed": seed, "kills": []}
    viol = {}
    common = dict(store=store_path, world=world_path, goal=goal, rounds=rounds, batch=batch, log=log_path)
    try:
        make_world(world_name, world_path).close()
        for g, delay in enumerate(list(delays) + [None]):
            marker = os.path.join(workdir, "marker-%d" % g)
            proc = _spawn(script, "mixed", marker=marker, seed=seed * 1000 + g, **common)
            if delay is None:
                proc.wait(timeout=300)
                res["final_returncode"] = proc.returncode
                if proc.returncode != 0:
                    res["final_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
                proc.stderr.close()
                break
            deadline = time.time() + 60
            while not os.path.exists(marker) and proc.poll() is None and time.time() < deadline:
                time.sleep(0.0005)
            time.sleep(delay)
            alive = proc.poll() is None
            if alive:
                os.kill(proc.pid, signal.SIGKILL)
            proc.wait(timeout=60)
            proc.stderr.close()
            phase, hook = _last_marks(marker)
            kill = {"generation": g, "delay_s": delay, "killed": proc.returncode == -signal.SIGKILL, "phase": phase,
                    "last_hook": hook, "violations": 0}
            world = SimWorld.open(world_path)
            if os.path.exists(store_path):
                before = sum(viol.get(name, 0) for name in CHECKS)
                report = check(store_path, world, None, HarnessLog(log_path))
                _merge(viol, report)
                kill.update(violations=sum(viol.get(name, 0) for name in CHECKS) - before, effects=report["n_effects"],
                            open_effects=len(report["pending"]), taps=report["n_taps"])
            world.sleep(RESTART_DELAY_S)
            world.close()
            res["kills"].append(kill)
        world = SimWorld.open(world_path)
        world.sleep(TRUTH_WAIT_S)
        report = check(store_path, world, None, HarnessLog(log_path))
        _merge(viol, report)
        t = truth(store_path, world)
        statuses = {}
        for status in report["statuses"].values():
            statuses[status] = statuses.get(status, 0) + 1
        res.update({"violations": {name: viol.get(name, 0) for name in CHECKS},
                    "violation_messages": viol.get("messages", [])[:5], "effects": report["n_effects"],
                    "taps": report["n_taps"], "max_taps_per_permit": report["max_taps_per_permit"],
                    "open_at_end": len(report["pending"]), "statuses": statuses, "expired": len(report["expired"]),
                    "abandoned": len(report["abandoned"]), "dup": t["dup"],
                    "dup_by_controller_reissue": t["dup_by_controller_reissue"], "dup_by_user_reissue": t["dup_by_user_reissue"],
                    "false_completion": t["false_completion"], "abandoned_but_applied": t["abandoned_but_applied"]})
        world.close()
        return res
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


# --------------------------------------------------------------------------
# Named cases of reframe.md Section 7
# --------------------------------------------------------------------------

def run_stale_views(declare_shared: bool, hook=None, k: int = 1) -> dict:
    """Two views of one stale store.  The tap applied locally, but the list
    cache is stale, so `list_view` and `stale_cache_view` both read 0.  The
    policy lists only these two views and needs two independent absent sources.
    With the shared source declared they count once: no reissue.  With the
    declaration removed (a wrong adapter) they count twice: reissue, duplicate."""
    from gx import Policy
    workdir = tempfile.mkdtemp(prefix="gx-e0s-")
    store_path = os.path.join(workdir, "store.db")
    bus = EventBus()
    world = SimWorld(None, "clean", stale_cache=True, events=bus)
    policy = Policy(name="two-cache-views", variant="passive", observations=("list_view", "stale_cache_view"),
                    min_independent_absent=2, horizon_s=POLICY_HORIZON_S)
    viol = {}

    def phase(hook, first):
        store = Store(store_path, clock=world.now)
        try:
            gw = Gateway(store, SimAdapter(world, declare_shared_source=declare_shared), hook=hook)
            if first:
                p = gw.propose(TASK, APP, ACCOUNT, OPERATION, ARGS, "local")
                gw.dispatch(p.effect_id)
            for effect in gw.pending():
                if effect["status"] == PREPARED:
                    gw.dispatch(effect["effect_id"])
                run(policy, effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
        finally:
            store.close()

    try:
        try:
            phase(raise_at(hook, k) if hook else None, True)
            reached = False
        except Crash:
            reached = True
        _merge(viol, audit(store_path, world.taps(), expected_first("local")))
        world.sleep(RESTART_DELAY_S)
        phase(None, False)
        world.sleep(TRUTH_WAIT_S)
        report = audit(store_path, world.taps(), expected_first("local"))
        _merge(viol, report)
        out = _summary(store_path, world, report, None, viol)
        out.update(declare_shared=declare_shared, hook=hook, k=k, kill_reached=reached,
                   reissued="terminal_absence" in out["attempt_authorities"])
        return out
    finally:
        world.close()
        shutil.rmtree(workdir, ignore_errors=True)


def run_identical_legit(variant: str, hook=None, k: int = 1) -> dict:
    """Two legitimate effects with identical content under different task keys.

    variant "B_while_A_unresolved"  B is proposed while A is MAY_HAVE_DISPATCHED: rule 2 must refuse it
            "B_tap_lost"            the same, and B's own tap (after the user override) has no effect
            "B_after_A_confirmed"   B is proposed after A is CONFIRMED: rule 2 does not apply
    The optional kill is placed in B's dispatch after the user override."""
    workdir = tempfile.mkdtemp(prefix="gx-e0i-")
    store_path = os.path.join(workdir, "store.db")
    bus = EventBus()
    if variant == "B_tap_lost":
        world = SimWorld(None, "not_applied", fault_attempts=(), fault_taps=(2,), events=bus)
    else:
        world = SimWorld(None, "clean", events=bus)
    goal, viol, out = "remote", {}, {"variant": variant, "hook": hook, "k": k}

    def resolve(gw, adapter):
        started = world.now()
        for effect in gw.pending():
            if effect["status"] == PREPARED:
                gw.dispatch(effect["effect_id"])
            run(policy_for(adapter, goal), effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
        to_horizon(gw, adapter, world, bus, started)

    try:
        store = Store(store_path, clock=world.now)
        adapter = SimAdapter(world)
        gw = Gateway(store, adapter, hook=raise_at(hook, k) if hook else None)
        reached = False
        try:
            a = gw.propose("task-A", APP, ACCOUNT, OPERATION, ARGS, goal)
            # The kill hook is armed only for B's dispatch: count A's firings out.
            gw.hook = None
            gw.dispatch(a.effect_id)
            if variant == "B_after_A_confirmed":
                run(policy_for(adapter, goal), a.effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            b = gw.propose("task-B", APP, ACCOUNT, OPERATION, dict(ARGS), goal)
            out.update(resolution=b.resolution, rule=b.rule, dispatchable=b.dispatchable,
                       same_handle=b.effect_id == a.effect_id, a_status_when_b_proposed=b.status
                       if b.effect_id == a.effect_id else gw.effect(a.effect_id)["status"])
            taps_before = len(world.taps())
            silent = gw.dispatch(b.effect_id)             # an agent that ignores `dispatchable`
            out["silent_dispatch_refused"] = (not silent.dispatched) if b.resolution == "suspected_same" else None
            out["taps_added_before_user"] = len(world.taps()) - taps_before
            if b.resolution == "suspected_same":
                b2 = gw.authorize_distinct(b, {"user_accepted": True, "by": "user", "note": "a second identical event is intended"})
                out["user_split_new_effect"] = b2.effect_id != a.effect_id
                gw.hook = raise_at(hook, k) if hook else None
                gw.dispatch(b2.effect_id)
            gw.hook = None
            resolve(gw, adapter)
        except Crash:
            reached = True
        finally:
            store.close()
        _merge(viol, audit(store_path, world.taps()))
        world.sleep(RESTART_DELAY_S)
        store = Store(store_path, clock=world.now)
        try:
            adapter = SimAdapter(world)
            resolve(Gateway(store, adapter), adapter)
        finally:
            store.close()
        world.sleep(TRUTH_WAIT_S)
        report = audit(store_path, world.taps())
        _merge(viol, report)
        t = truth(store_path, world, intended=2)
        out.update(kill_reached=reached, violations={name: viol.get(name, 0) for name in CHECKS},
                   effects=report["n_effects"], taps=report["n_taps"], max_taps_per_permit=report["max_taps_per_permit"],
                   statuses=sorted(report["statuses"].values()), instances=world.instances(goal, default_normalise(OPERATION, ARGS)),
                   dup=t["dup"], false_completion=t["false_completion"],
                   confirmed_without_own_instance=t["confirmed_without_own_instance"])
        return out
    finally:
        world.close()
        shutil.rmtree(workdir, ignore_errors=True)
