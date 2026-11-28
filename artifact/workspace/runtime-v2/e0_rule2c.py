#!/usr/bin/env python3
"""Crash-point enumeration for identity rule 2c (`Gateway(rule2_confirmed_window_s=W)`).

    python3 e0_rule2c.py               # results/e0_rule2c.json (about a minute)

The path under test: an effect is proposed, dispatched and CONFIRMED; then an identical proposal arrives under
another task key inside the window (refused: suspected_same, blocker_confirmed_recently); the caller tries to
dispatch the returned handle anyway (refused); in the variant `user_separates` the user authority then separates
the pair (`authorize_distinct`), the new effect is dispatched and confirmed, and a third identical proposal under a
third key is refused again.

The workload is restart-safe: after a kill it is simply run again from the top on the reopened store (recover what
is pending, then replan), as a restarted controller and agent would.  Kill points:
  * every firing of every gateway / policy crash hook during the workload (in-process `Crash`, and a real SIGKILL of
    a child process at the same points);
  * five harness points around the new path, where no hook fires: before the refused proposal, after it, after the
    refused dispatch, after the user-authority separation, after the third proposal.
After the recovery pass each trial is audited (`gx.audit.audit`, I1 to I5, SM, EX, tap times on the shared clock) and
compared with the world's truth.  Everything runs against gx.simapp, a test double.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import e0_lib as L  # noqa: E402
from gx import (ALL_HOOKS, CONFIRMED, PREPARED, Crash, EventBus, Gateway, Store, counting_hook, raise_at, run,  # noqa: E402
                sigkill_at)
from gx.audit import CHECKS, audit  # noqa: E402
from gx.simapp import SimAdapter, SimWorld  # noqa: E402

W = 600.0
WORLDS = ("clean", "applied_reply_lost", "not_applied")
VARIANTS = ("refuse_only", "user_separates")
HARNESS_POINTS = ("harness:before_2c_proposal", "harness:after_2c_refusal", "harness:after_refused_dispatch",
                  "harness:after_user_distinct", "harness:after_third_proposal")
USER = {"user_accepted": True, "by": "user", "note": "yes, send it a second time"}
APP, ACCT, OP, GOAL = "simapp", "acct", "create_event", "remote"


def make_world(name, path):
    if name == "clean":
        return SimWorld(path, "clean")
    return L.make_world(name, path)


def workload(store_path, world, bus, hook, variant, trace):
    """One pass.  Safe to run again after a kill at any point."""
    fire = (lambda name: hook(name, {})) if hook else (lambda name: None)
    adapter = SimAdapter(world)
    gw = Gateway(Store(store_path, clock=world.now), adapter, hook=hook, rule2_confirmed_window_s=W)
    policy = L.policy_for(adapter, GOAL)
    go = lambda eid: run(policy, eid, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
    try:
        for e in gw.pending():                                   # the controller after a restart
            if e["status"] == PREPARED and not e["expired"]:
                gw.dispatch(e["effect_id"])
            go(e["effect_id"])
        p1 = gw.propose("t1", APP, ACCT, OP, dict(L.ARGS), GOAL)
        trace["handed"].add(p1.effect_id)
        if p1.dispatchable:
            gw.dispatch(p1.effect_id)
        go(p1.effect_id)
        trace["t1_status"] = gw.effect(p1.effect_id)["status"]
        fire("harness:before_2c_proposal")
        q = gw.propose("t2", APP, ACCT, OP, dict(L.ARGS_REFORMATTED), GOAL)      # equal after normalisation
        trace["t2_resolutions"].append([q.resolution, q.blocker_confirmed_recently is not None, q.dispatchable])
        fire("harness:after_2c_refusal")
        if q.resolution == "suspected_same":
            trace["refused_dispatch"].append(gw.dispatch(q.effect_id).dispatched)   # the caller tries anyway
        fire("harness:after_refused_dispatch")
        if variant == "user_separates":
            if q.resolution == "suspected_same":
                eid2 = gw.authorize_distinct(q, USER).effect_id
            else:                                                # rule 1: the separation was committed before a kill
                eid2 = q.effect_id
            trace["handed"].add(eid2)
            fire("harness:after_user_distinct")
            if gw.effect(eid2)["status"] == PREPARED:
                gw.dispatch(eid2)
            go(eid2)
            trace["t2_status"] = gw.effect(eid2)["status"]
            z = gw.propose("t3", APP, ACCT, OP, dict(L.ARGS), GOAL)
            trace["t3_resolutions"].append([z.resolution, z.blocker_confirmed_recently is not None, z.dispatchable])
            if z.resolution == "suspected_same":
                trace["refused_dispatch"].append(gw.dispatch(z.effect_id).dispatched)
            fire("harness:after_third_proposal")
    finally:
        gw.store.close()


def new_trace():
    return {"handed": set(), "t2_resolutions": [], "t3_resolutions": [], "refused_dispatch": []}


def finish(store_path, world, variant, trace, row):
    """Audit and truth after the recovery pass."""
    world.sleep(L.TRUTH_WAIT_S)
    taps = world.taps()
    report = audit(store_path, taps, None, known_effect_ids=sorted(trace["handed"]), store_cls=Store, shared_clock=True)
    per_permit = {}
    for t in taps:
        per_permit[(t["effect_id"], t["attempt"])] = per_permit.get((t["effect_id"], t["attempt"]), 0) + 1
    store = Store(store_path, clock=world.now)
    try:
        effects = store.effects()
        props = [dict(r) for r in store.db.execute("SELECT task_key, resolution FROM proposals ORDER BY proposal_id")]
    finally:
        store.close()
    content = effects[0]["arguments_normalised"] if effects else ""
    instances = world.instances(GOAL, content)
    wanted = 2 if variant == "user_separates" else 1
    by_task = {}
    for e in effects:
        by_task.setdefault(e["task_key"], []).append(e["status"])
    row.update(
        violations={c: len(report["violations"].get(c, [])) for c in CHECKS}, audit_ok=bool(report["ok"]),
        violation_messages=[m for c in CHECKS for m in report["violations"].get(c, [])][:6],
        taps=len(taps), max_taps_per_permit=max(per_permit.values(), default=0), effects=len(effects),
        effects_by_task={k: v for k, v in by_task.items()}, instances=instances, wanted_instances=wanted,
        dup=int(instances > wanted), missing=int(instances < wanted),
        t2_has_effect=int("t2" in by_task), t3_has_effect=int("t3" in by_task),
        refusals_2c_t2=sum(1 for r in trace["t2_resolutions"] if r[0] == "suspected_same" and r[1]),
        refusals_2c_t3=sum(1 for r in trace["t3_resolutions"] if r[0] == "suspected_same" and r[1]),
        any_refused_dispatch_tapped=int(any(trace["refused_dispatch"])),
        suspected_rows=sum(1 for p in props if p["resolution"] == "suspected_same"),
        all_confirmed=int(all(s == CONFIRMED for v in by_task.values() for s in v)))
    # what must hold on this path, beyond the audit
    wrong = []
    if row["max_taps_per_permit"] > 1:
        wrong.append("more than one tap on a permit")
    if row["any_refused_dispatch_tapped"]:
        wrong.append("a refused handle was dispatched")
    if row["t3_has_effect"]:
        wrong.append("the third proposal created an effect")
    if variant == "refuse_only" and (row["t2_has_effect"] or instances > 1):
        wrong.append("refusal did not hold (t2 effect %d, instances %d)" % (row["t2_has_effect"], instances))
    if variant == "user_separates" and (len(by_task.get("t2", [])) != 1 or len(effects) != 2):
        wrong.append("separation did not create exactly one effect (effects %d)" % len(effects))
    if variant == "user_separates" and instances > 2:
        wrong.append("more than two instances")
    row["path_errors"] = wrong
    return row


def count_firings(world_name, variant):
    d = tempfile.mkdtemp(prefix="gx-2c-")
    try:
        world, bus, counts, trace = make_world(world_name, None), EventBus(), {}, new_trace()
        world.events = bus
        workload(os.path.join(d, "s.db"), world, bus, counting_hook(counts), variant, trace)
        world.close()
        return counts
    finally:
        shutil.rmtree(d, ignore_errors=True)


def trial_inprocess(world_name, variant, hook_name, k):
    d = tempfile.mkdtemp(prefix="gx-2c-")
    row = dict(mode="raise", world=world_name, variant=variant, hook=hook_name, k=k)
    try:
        path = os.path.join(d, "s.db")
        bus = EventBus()
        world = make_world(world_name, None)
        world.events = bus
        trace = new_trace()
        try:
            workload(path, world, bus, raise_at(hook_name, k) if hook_name else None, variant, trace)
            row["kill_reached"] = hook_name is None
        except Crash:
            row["kill_reached"] = True
        if hook_name:
            world.sleep(L.RESTART_DELAY_S)
            workload(path, world, bus, None, variant, trace)     # the recovery pass
        finish(path, world, variant, trace, row)
        world.close()
        return row
    finally:
        shutil.rmtree(d, ignore_errors=True)


def child(argv):
    opt = dict(a.split("=", 1) for a in argv)
    bus = EventBus()
    world = SimWorld.open(opt["world"], events=bus)
    workload(opt["store"], world, bus, sigkill_at(opt["hook"], int(opt["k"]), marker=opt["marker"]), opt["variant"], new_trace())
    world.close()
    return 0


def trial_sigkill(world_name, variant, hook_name, k):
    d = tempfile.mkdtemp(prefix="gx-2c-")
    row = dict(mode="sigkill", world=world_name, variant=variant, hook=hook_name, k=k)
    try:
        path, wpath, marker = os.path.join(d, "s.db"), os.path.join(d, "world.db"), os.path.join(d, "marker")
        make_world(world_name, wpath).close()
        proc = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", "world=" + wpath, "store=" + path,
                               "hook=" + hook_name, "k=%d" % k, "marker=" + marker, "variant=" + variant],
                              stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120)
        row["kill_reached"] = proc.returncode == -signal.SIGKILL and os.path.exists(marker)
        row["child_returncode"] = proc.returncode
        bus = EventBus()
        world = SimWorld.open(wpath, events=bus)
        trace = new_trace()
        world.sleep(L.RESTART_DELAY_S)
        workload(path, world, bus, None, variant, trace)         # the recovery pass, in the parent
        store = Store(path, clock=world.now)
        trace["handed"] |= {e["effect_id"] for e in store.effects()}   # the child's hand-over list died with it
        store.close()
        finish(path, world, variant, trace, row)
        world.close()
        return row
    finally:
        shutil.rmtree(d, ignore_errors=True)


def summarise(rows):
    out = dict(trials=len(rows), kills_reached=sum(bool(r["kill_reached"]) for r in rows),
               trials_with_violation=sum(not r["audit_ok"] for r in rows),
               violations={c: sum(r["violations"][c] for r in rows) for c in CHECKS},
               max_taps_per_permit=max((r["max_taps_per_permit"] for r in rows), default=0),
               trials_with_path_error=sum(bool(r["path_errors"]) for r in rows),
               refused_handle_dispatched=sum(r["any_refused_dispatch_tapped"] for r in rows),
               dup=sum(r["dup"] for r in rows), missing=sum(r["missing"] for r in rows),
               confirmed_but_missing=sum(r["missing"] and r["all_confirmed"] for r in rows),
               missing_and_first_effect_left_open=sum(r["missing"] and not r["all_confirmed"] for r in rows),
               third_proposal_created_effect=sum(r["t3_has_effect"] for r in rows),
               instances={str(n): sum(r["instances"] == n for r in rows) for n in sorted({r["instances"] for r in rows})})
    return out


def main():
    t0 = time.time()
    rows, firings = [], {}
    for world in WORLDS:
        for variant in VARIANTS:
            rows.append(dict(trial_inprocess(world, variant, None, 0), mode="no_kill"))
            counts = count_firings(world, variant)
            firings["%s|%s" % (world, variant)] = counts
            points = [(h, k) for h in list(ALL_HOOKS) for k in range(1, counts.get(h, 0) + 1)]
            points += [(h, 1) for h in HARNESS_POINTS if not (variant == "refuse_only" and h in HARNESS_POINTS[3:])]
            for h, k in points:
                rows.append(trial_inprocess(world, variant, h, k))
                rows.append(trial_sigkill(world, variant, h, k))
    kills = [r for r in rows if r["mode"] != "no_kill"]
    result = dict(
        about="crash-point enumeration of identity rule 2c (confirmed-recently window), runtime-v2, simulated app",
        window_s=W, worlds=list(WORLDS), variants=list(VARIANTS), harness_points=list(HARNESS_POINTS),
        hook_firings_per_pass=firings, seconds=None,
        totals=summarise(kills), controls_no_kill=summarise([r for r in rows if r["mode"] == "no_kill"]),
        by_mode={m: summarise([r for r in kills if r["mode"] == m]) for m in ("raise", "sigkill")},
        by_variant={v: summarise([r for r in kills if r["variant"] == v]) for v in VARIANTS},
        by_world={w: summarise([r for r in kills if r["world"] == w]) for w in WORLDS},
        by_world_and_variant={"%s|%s" % (w, v): summarise([r for r in kills if r["world"] == w and r["variant"] == v])
                              for w in WORLDS for v in VARIANTS},
        controls_by_world_and_variant={"%s|%s" % (w, v): summarise([r for r in rows if r["mode"] == "no_kill" and r["world"] == w and r["variant"] == v])
                                       for w in WORLDS for v in VARIANTS},
        around_the_refusal=summarise([r for r in kills if r["hook"] in HARNESS_POINTS[:3]]),
        around_the_user_separation=summarise([r for r in kills if r["hook"] in HARNESS_POINTS[3:]
                                              or (r["variant"] == "user_separates" and r["hook"] in ("before_status_commit", "after_status_commit"))]),
        hooks_never_fired=[h for h in ALL_HOOKS if not any(c.get(h) for c in firings.values())],
        failing=[{k: r[k] for k in ("mode", "world", "variant", "hook", "k", "violation_messages", "path_errors", "instances")}
                 for r in rows if (not r["audit_ok"]) or r["path_errors"]][:40],
        rows=rows)
    result["seconds"] = round(time.time() - t0, 1)
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    with open(os.path.join(ROOT, "results", "e0_rule2c.json"), "w") as fh:
        json.dump(result, fh, indent=1, default=sorted)
    print(json.dumps({k: result[k] for k in ("totals", "controls_no_kill", "by_mode", "around_the_refusal",
                                             "around_the_user_separation", "hooks_never_fired", "seconds")}, indent=1))
    print("failing:", json.dumps(result["failing"][:8], indent=1))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        sys.exit(child(sys.argv[2:]))
    main()
