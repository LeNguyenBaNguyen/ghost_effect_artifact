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

from gx import (HOOKS, Backoff, Crash, DispatchResult, EventBus, Gateway, Scheduler, Store, Wait, active,  # noqa: E402
                counting_hook, event_driven, raise_at, run, sigkill_at)
from gx.adapter import default_normalise  # noqa: E402
from gx.audit import CHECKS, audit  # noqa: E402
from gx.simapp import SimAdapter, SimWorld  # noqa: E402
from gx.store import CONFIRMED, MAY_HAVE_DISPATCHED, PREPARED, REISSUE_AUTHORIZED, StoreError  # noqa: E402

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
GOALS = ("local", "remote")
REPLANS = ("none", "same_key_reworded", "new_key_reformatted")
RESTART_DELAY_S = 1.0
TRUTH_WAIT_S = 150.0          # longer than any late commit in WORLDS
POLICY_HORIZON_S = 120.0


def make_world(name, path=None, events=None, **override):
    params = dict(WORLDS[name])
    params.update(override)
    return SimWorld(path, events=events, **params)


def policy_for(adapter, goal):
    """The frozen policy used throughout E0: the default rule, active acquisition."""
    return active(adapter, goal, waits=(Wait("event", 10.0, "sync_finished"), Wait("fixed", 5.0)),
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


def to_horizon(gw, adapter, world, bus, started):
    """Serve what is still open (PENDING or UNRESOLVED) until the horizon:
    event-driven checks, no reissue.  Returns the scheduler report as a dict."""
    remaining = POLICY_HORIZON_S - (world.now() - started)
    if remaining <= 0:
        return None
    scheduler = Scheduler(gw, lambda effect: policy_for(adapter, effect["goal_scope"]),
                          event_driven(SCHEDULER_EVENTS, Backoff(5.0, 2.0, 60.0)),
                          clock=world.now, sleep=world.sleep, events=bus)
    return scheduler.run(remaining).to_dict()


def phase_main(store_path, world, bus, hook, goal, gateway_cls=Gateway, n_effects=1):
    store = Store(store_path, clock=world.now)
    try:
        adapter = SimAdapter(world)
        gw = gateway_cls(store, adapter, hook=hook)
        policy = policy_for(adapter, goal)
        out, started = [], world.now()
        for i in range(n_effects):
            args = ARGS if n_effects == 1 else dict(ARGS, title="%s #%d" % (ARGS["title"], i))
            task = TASK if n_effects == 1 else "%s-%d" % (TASK, i)
            p = gw.propose(task, APP, ACCOUNT, OPERATION, args, goal, wording="original")
            gw.dispatch(p.effect_id)
            traj = run(policy, p.effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
            out.append({"effect_id": p.effect_id, "status": traj.status})
        if n_effects == 1:
            to_horizon(gw, adapter, world, bus, started)
        return out
    finally:
        store.close()


def phase_recover(store_path, world, bus, hook, replan, goal, gateway_cls=Gateway):
    """A fresh gateway on the reopened store.  Returns what the replan did."""
    store = Store(store_path, clock=world.now)
    info = {"replan": replan, "replan_resolution": None, "replan_rule": None, "replan_effect_id": None,
            "redo_dispatched": None, "redo_status_before": None, "trajectories": []}
    try:
        adapter = SimAdapter(world)
        gw = gateway_cls(store, adapter, hook=hook)
        started = world.now()
        if replan != "none":
            if replan == "same_key_reworded":
                # Also proposes the OTHER goal scope: the recorded goal must not change (I4).
                other = "local" if goal == "remote" else "remote"
                p = gw.propose(TASK, APP, ACCOUNT, OPERATION, ARGS_REWORDED, other, wording="reworded replan")
            elif replan == "new_key_reformatted":
                p = gw.propose(TASK_REPLAN, APP, ACCOUNT, OPERATION, ARGS_REFORMATTED, goal, wording="reformatted replan")
            else:
                raise ValueError(replan)
            info.update(replan_resolution=p.resolution, replan_rule=p.rule, replan_effect_id=p.effect_id,
                        replan_dispatchable=p.dispatchable, redo_status_before=p.status)
            # Agent-style redo: the replanned agent taps "send" again whatever the proposal said.
            info["redo_dispatched"] = gw.dispatch(p.effect_id).dispatched
        for effect in gw.pending():
            if effect["status"] == PREPARED:          # the permit was never consumed: nothing was sent yet
                gw.dispatch(effect["effect_id"])
            traj = run(policy_for(adapter, effect["goal_scope"]), effect["effect_id"], gateway=gw, clock=world.now,
                       sleep=world.sleep, events=bus)
            info["trajectories"].append({"effect_id": effect["effect_id"], "status": traj.status,
                                         "authority": traj.authority, "reason": traj.reason,
                                         "screen_acquisitions": traj.screen_acquisitions, "elapsed_s": traj.elapsed_s})
        info["scheduler"] = to_horizon(gw, adapter, world, bus, started)
        return info
    finally:
        store.close()


# --------------------------------------------------------------------------
# Audit and truth
# --------------------------------------------------------------------------

def expected_first(goal):
    """What the harness knows it proposed first (independent of the store)."""
    return {TASK: {"goal_scope": goal, "arguments": default_normalise(OPERATION, ARGS)}}


def truth(store_path, world, intended=1):
    """Losses by the world's own state.  `intended` = instances the user wanted per content."""
    store = Store(store_path, clock=world.now)
    try:
        effects = store.effects()
        authorities = {e["effect_id"]: [a["authority"] for a in store.attempts(e["effect_id"])] for e in effects}
    finally:
        store.close()
    contents = {}
    for e in effects:
        contents.setdefault((e["goal_scope"], e["arguments_normalised"]), []).append(e)
    dup = dup_controller = false_completion = on_sibling = 0
    for (goal, content), group in contents.items():
        instances = world.instances(goal, content)
        if instances > intended:
            dup += 1
            if any("terminal_absence" in authorities[e["effect_id"]] for e in group):
                dup_controller += 1
        confirmed = [e for e in group if e["status"] == CONFIRMED]
        # The goal predicate at the horizon: as many instances as confirmed intents (at most `intended`).
        false_completion += max(0, min(len(confirmed), intended) - instances)
        on_sibling += sum(1 for e in confirmed if world.effect_instances(goal, e["effect_id"]) == 0)
    return {"dup": dup, "dup_by_controller_reissue": dup_controller, "false_completion": false_completion,
            "confirmed_without_own_instance": on_sibling,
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

    def key(self):
        return asdict(self)


def _combine(*hooks):
    hooks = [h for h in hooks if h is not None]

    def hook(name, context):
        for h in hooks:
            h(name, context)
    return hook


def run_trial(trial: Trial) -> dict:
    gateway_cls = GATEWAYS[trial.gateway]
    workdir = tempfile.mkdtemp(prefix="gx-e0-")
    store_path = os.path.join(workdir, "store.db")
    bus = EventBus()
    world = make_world(trial.world, events=bus)
    viol, res = {}, dict(trial.key())
    try:
        main_counts, rec_counts = {}, {}
        killer = raise_at(trial.hook, trial.k) if trial.hook else None
        try:
            phase_main(store_path, world, bus, _combine(counting_hook(main_counts), killer), trial.goal, gateway_cls)
            res["kill_reached"] = False
        except Crash:
            res["kill_reached"] = True
        report = audit(store_path, world.taps(), expected_first(trial.goal))
        _merge(viol, report)
        res["status_after_kill"] = sorted(report["statuses"].values())
        res["taps_after_kill"] = report["n_taps"]
        world.sleep(RESTART_DELAY_S)
        if trial.hook2:
            try:
                info = phase_recover(store_path, world, bus, raise_at(trial.hook2, trial.k2), trial.replan, trial.goal,
                                     gateway_cls)
                res["kill2_reached"] = False
            except Crash:
                res["kill2_reached"] = True
                info = None
            _merge(viol, audit(store_path, world.taps(), expected_first(trial.goal)))
            world.sleep(RESTART_DELAY_S)
            last = phase_recover(store_path, world, bus, None, "none", trial.goal, gateway_cls)
            info = info or last
        else:
            info = phase_recover(store_path, world, bus, counting_hook(rec_counts), trial.replan, trial.goal, gateway_cls)
        world.sleep(TRUTH_WAIT_S)
        report = audit(store_path, world.taps(), expected_first(trial.goal))
        _merge(viol, report)
        res.update(_summary(store_path, world, report, info, viol))
        res["main_firings"], res["recovery_firings"] = main_counts, rec_counts
        return res
    finally:
        world.close()
        shutil.rmtree(workdir, ignore_errors=True)


def _summary(store_path, world, report, info, viol, intended=1):
    store = Store(store_path, clock=world.now)
    try:
        effects = store.effects()
        original = next((e for e in effects if e["task_key"] == TASK), None)
        attempts = store.attempts(original["effect_id"]) if original else []
    finally:
        store.close()
    t = truth(store_path, world, intended)
    out = {"violations": {name: viol.get(name, 0) for name in CHECKS}, "violation_messages": viol.get("messages", [])[:5],
           "max_taps_per_permit": report["max_taps_per_permit"], "taps": report["n_taps"], "effects": len(effects),
           "attempts": len(attempts), "status": original["status"] if original else None,
           "attempt_authorities": [a["authority"] for a in attempts],
           "goal_recorded": original["goal_scope"] if original else None,
           "dup": t["dup"], "dup_by_controller_reissue": t["dup_by_controller_reissue"],
           "false_completion": t["false_completion"], "open_late_commits": t["open_late_commits"],
           "confirmed_without_own_instance": t["confirmed_without_own_instance"],
           "instances": max(t["instances"].values(), default=0)}
    if info:
        out.update({k: info.get(k) for k in ("replan_resolution", "replan_rule", "redo_dispatched", "redo_status_before")})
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
    hook = None
    if opt.get("hook"):
        hook = sigkill_at(opt["hook"], int(opt.get("k", 1)), marker=opt.get("marker"), block=opt.get("kill") == "block")
    if phase == "main":
        phase_main(opt["store"], world, bus, hook, opt["goal"])
    elif phase == "workload":
        with open(opt["marker"], "w") as fh:
            fh.write("ready\n")
        phase_main(opt["store"], world, bus, None, opt["goal"], n_effects=int(opt["n"]))
    elif phase == "recover":
        info = phase_recover(opt["store"], world, bus, hook, opt.get("replan", "none"), opt["goal"])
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
    res = dict(trial.key(), kill_mode=kill_mode, audit_before_recovery=audit_before_recovery)
    viol = {}
    try:
        make_world(trial.world, world_path).close()
        proc = _spawn(script, "main", store=store_path, world=world_path, goal=trial.goal, hook=trial.hook, k=trial.k,
                      kill=kill_mode, marker=marker)
        killed, seen = _kill_child(proc, marker, kill_mode)
        res.update(kill_reached=killed, marker_seen=seen, child_returncode=proc.returncode)
        if not killed:
            res["child_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
        proc.stderr.close()
        world = SimWorld.open(world_path)
        if audit_before_recovery:
            _merge(viol, audit(store_path, world.taps(), expected_first(trial.goal)))
        world.sleep(RESTART_DELAY_S)
        world.close()
        if trial.hook2:
            marker2 = os.path.join(workdir, "marker2")
            proc = _spawn(script, "recover", store=store_path, world=world_path, goal=trial.goal, replan=trial.replan,
                          hook=trial.hook2, k=trial.k2, kill=kill_mode, marker=marker2, out=out)
            killed2, _ = _kill_child(proc, marker2, kill_mode)
            proc.stderr.close()
            res["kill2_reached"] = killed2
            world = SimWorld.open(world_path)
            _merge(viol, audit(store_path, world.taps(), expected_first(trial.goal)))
            world.sleep(RESTART_DELAY_S)
            world.close()
            replan = "none" if killed2 else None
        else:
            replan = trial.replan
        info = None
        if replan is not None:
            proc = _spawn(script, "recover", store=store_path, world=world_path, goal=trial.goal, replan=replan, out=out)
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
        report = audit(store_path, world.taps(), expected_first(trial.goal))
        _merge(viol, report)
        res.update(_summary(store_path, world, report, info, viol))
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
    res = {"world": world_name, "goal": goal, "n_effects": n_effects, "kill_after_s": kill_after_s}
    viol = {}
    try:
        make_world(world_name, world_path).close()
        proc = _spawn(script, "workload", store=store_path, world=world_path, goal=goal, n=n_effects, marker=marker)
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
        report = audit(store_path, world.taps()) if os.path.exists(store_path) else None
        if report:
            _merge(viol, report)
            res["effects_at_kill"] = report["n_effects"]
            res["taps_at_kill"] = report["n_taps"]
            res["unresolved_at_kill"] = len(report["pending"])
        world.sleep(RESTART_DELAY_S)
        world.close()
        proc = _spawn(script, "recover", store=store_path, world=world_path, goal=goal, replan="none", out=out)
        proc.wait(timeout=300)
        res["recover_returncode"] = proc.returncode
        if proc.returncode != 0:
            res["recover_stderr"] = proc.stderr.read().decode(errors="replace")[-400:]
        proc.stderr.close()
        world = SimWorld.open(world_path)
        world.sleep(TRUTH_WAIT_S)
        report = audit(store_path, world.taps())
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
