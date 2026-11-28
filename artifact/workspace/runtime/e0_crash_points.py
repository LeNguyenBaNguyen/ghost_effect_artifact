#!/usr/bin/env python3
"""E0: crash-point enumeration on the store and gateway (reframe.md Section 7, hypothesis H1).

    python3 e0_crash_points.py            # full run, writes results/e0.json and results/e0_trials.jsonl
    python3 e0_crash_points.py --quick    # a small sample (used while developing)

Everything runs against gx.simapp, a test double.  See RESULTS.md for what the
numbers do and do not show.  RESULTS.md is written from the JSON by make_results.py.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import e0_lib as L  # noqa: E402
from gx.audit import CHECKS  # noqa: E402

SCRIPT = os.path.abspath(__file__)


def nviol(r):
    return sum(r["violations"].values())


def aggregate(rows, keys):
    """Group trial rows and count what the invariant table reports."""
    table = {}
    for r in rows:
        key = tuple(r.get(k) for k in keys)
        cell = table.setdefault(key, {"trials": 0, "kills_reached": 0, "trials_with_violation": 0,
                                      "violations": {c: 0 for c in CHECKS}, "max_taps_per_permit": 0,
                                      "dup": 0, "dup_by_controller_reissue": 0, "false_completion": 0,
                                      "status": {}})
        cell["trials"] += 1
        cell["kills_reached"] += int(bool(r.get("kill_reached"))) if r.get("kill2_reached") is None else int(
            bool(r.get("kill_reached")) and bool(r.get("kill2_reached")))
        cell["trials_with_violation"] += int(nviol(r) > 0)
        for c in CHECKS:
            cell["violations"][c] += r["violations"][c]
        cell["max_taps_per_permit"] = max(cell["max_taps_per_permit"], r["max_taps_per_permit"])
        cell["dup"] += r["dup"]
        cell["dup_by_controller_reissue"] += r.get("dup_by_controller_reissue", 0)
        cell["false_completion"] += r["false_completion"]
        cell["status"][str(r.get("status"))] = cell["status"].get(str(r.get("status")), 0) + 1
    return [dict(zip(keys, key), **cell) for key, cell in sorted(table.items(), key=lambda kv: [str(x) for x in kv[0]])]


def totals(rows):
    out = aggregate(rows, ())
    return out[0] if out else {"trials": 0}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--sigkills", type=int, default=240, help="single SIGKILL trials (at least 200 for the full run)")
    ap.add_argument("--double-sigkills", type=int, default=60)
    ap.add_argument("--untargeted", type=int, default=60)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "e0.json"))
    args = ap.parse_args(argv)
    rng = random.Random(args.seed)
    worlds = list(L.WORLDS)
    t_start = time.time()
    if args.quick:
        args.sigkills, args.double_sigkills, args.untargeted = 12, 6, 4
    trials_log = []

    def log(section, rows):
        for r in rows:
            row = {k: v for k, v in r.items() if k not in ("main_firings", "recovery_firings")}
            row["section"] = section
            trials_log.append(row)

    # ---- 0. controls: no kill ------------------------------------------------------------
    controls, firing = [], {}
    for w in worlds:
        for g in L.GOALS:
            for rp in L.REPLANS:
                r = L.run_trial(L.Trial(w, g, None, 1, rp))
                controls.append(r)
                if rp == "none":
                    firing[(w, g)] = r["main_firings"]
    log("control", controls)

    # ---- 1. one interruption, every firing of every hook, in process ------------------------
    single, rec_firings = [], {}
    for w in worlds:
        for g in L.GOALS:
            for h in L.HOOKS:
                ks = range(1, firing[(w, g)].get(h, 0) + 1)
                if args.quick:
                    ks = list(ks)[:2]
                for k in ks:
                    for rp in L.REPLANS:
                        r = L.run_trial(L.Trial(w, g, h, k, rp))
                        single.append(r)
                        if rp == "none":
                            rec_firings[(w, g, h, k)] = r["recovery_firings"]
    log("single", single)
    print("single interruption: %d trials, %d with a violation (%.1fs)"
          % (len(single), sum(nviol(r) > 0 for r in single), time.time() - t_start), flush=True)

    # ---- 2. a second interruption during recovery, every pair, in process -------------------
    double = []
    for (w, g, h, k), counts in rec_firings.items():
        for h2 in L.HOOKS:
            ks2 = range(1, counts.get(h2, 0) + 1)
            if args.quick:
                ks2 = list(ks2)[:1]
            for k2 in ks2:
                double.append(L.run_trial(L.Trial(w, g, h, k, "none", h2, k2)))
    log("double", double)
    print("second interruption: %d trials, %d with a violation (%.1fs)"
          % (len(double), sum(nviol(r) > 0 for r in double), time.time() - t_start), flush=True)

    # ---- 3. real SIGKILL of a child process -------------------------------------------------
    pool = [(w, g, h, k) for (w, g, h, k) in rec_firings]
    plans = []
    for i in range(args.sigkills):
        # The same number of kills in every (hook, world) cell; goal, firing, replan and kill mode are random.
        h, w = L.HOOKS[i % len(L.HOOKS)], worlds[(i // len(L.HOOKS)) % len(worlds)]
        w, g, h, k = rng.choice([c for c in pool if c[2] == h and c[0] == w])
        plans.append((L.Trial(w, g, h, k, rng.choice(L.REPLANS)), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        sigkill = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans))
    log("sigkill", sigkill)
    print("SIGKILL: %d trials, %d killed, %d with a violation (%.1fs)"
          % (len(sigkill), sum(r["kill_reached"] for r in sigkill), sum(nviol(r) > 0 for r in sigkill),
             time.time() - t_start), flush=True)

    plans2 = []
    doubles_pool = [(w, g, h, k, h2, k2) for (w, g, h, k), counts in rec_firings.items()
                    for h2 in L.HOOKS for k2 in range(1, counts.get(h2, 0) + 1)]
    for i in range(args.double_sigkills):
        h2 = L.HOOKS[i % len(L.HOOKS)]
        w, g, h, k, h2, k2 = rng.choice([c for c in doubles_pool if c[4] == h2])
        plans2.append((L.Trial(w, g, h, k, "none", h2, k2), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        sigkill2 = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans2))
    log("sigkill_double", sigkill2)
    print("SIGKILL twice: %d trials, %d killed twice, %d with a violation (%.1fs)"
          % (len(sigkill2), sum(r["kill_reached"] and r.get("kill2_reached") for r in sigkill2),
             sum(nviol(r) > 0 for r in sigkill2), time.time() - t_start), flush=True)

    # ---- 4. SIGKILL at a random time, not at a hook -----------------------------------------
    n_effects = 150
    measured = _time_workload(n_effects)
    uplans = [(rng.choice(worlds), rng.choice(L.GOALS), rng.uniform(0.0, measured)) for _ in range(args.untargeted)]
    with ThreadPoolExecutor(args.workers) as ex:
        untargeted = list(ex.map(lambda p: L.run_untargeted_trial(p[0], p[1], n_effects, p[2], SCRIPT), uplans))
    log("untargeted", untargeted)
    print("SIGKILL at a random time: %d trials, %d killed, %d with a violation (%.1fs)"
          % (len(untargeted), sum(r["kill_reached"] for r in untargeted), sum(nviol(r) > 0 for r in untargeted),
             time.time() - t_start), flush=True)

    # ---- 5. named cases ---------------------------------------------------------------------
    stale = [L.run_stale_views(d, h) for d in (True, False) for h in (None,) + L.HOOKS]
    legit = [L.run_identical_legit(v, h) for v in ("B_while_A_unresolved", "B_tap_lost")
             for h in (None, "before_permit_commit", "after_permit_commit_before_tap", "after_tap_before_observation")]
    legit.append(L.run_identical_legit("B_after_A_confirmed", None))

    # ---- 6. negative controls: wrong gateways must be caught --------------------------------
    negative = {}
    for name in ("tap_before_commit", "redo"):
        rows = []
        for w in L.REQUIRED_WORLDS:
            for g in L.GOALS:
                for h in L.HOOKS:
                    for rp in L.REPLANS:
                        rows.append(L.run_trial(L.Trial(w, g, h, 1, rp, gateway=name)))
        negative[name] = {"trials": len(rows), "trials_with_violation": sum(nviol(r) > 0 for r in rows),
                          "violations": {c: sum(r["violations"][c] for r in rows) for c in CHECKS},
                          "max_taps_per_permit": max(r["max_taps_per_permit"] for r in rows),
                          "example": next((r["violation_messages"][0] for r in rows if r["violation_messages"]), None)}

    # ---- summary ----------------------------------------------------------------------------
    replans = [r for r in single + sigkill if r.get("replan") != "none"]
    same_key = [r for r in replans if r["replan"] == "same_key_reworded"]
    new_key = [r for r in replans if r["replan"] == "new_key_reformatted"]
    new_effects = [r for r in new_key if r.get("replan_resolution") == "new"]
    redo_after_consumed = [r for r in replans if r.get("redo_status_before") not in (None, "PREPARED", "REISSUE_AUTHORIZED")
                           and r.get("replan_resolution") != "new"]
    all_rows = controls + single + double + sigkill + sigkill2
    kill_rows = single + double + sigkill + sigkill2
    held = [r for r in kill_rows if r["status"] != "CONFIRMED"]
    tapless = "after_permit_commit_before_tap"
    other_dups = [r for r in kill_rows if r["dup"] and not r["dup_by_controller_reissue"]]
    result = {
        "experiment": "E0 crash-point enumeration (simulated app; see RESULTS.md for scope)",
        "seed": args.seed, "quick": args.quick,
        "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                        "platform": platform.platform(), "machine": platform.machine()},
        "hooks": list(L.HOOKS), "worlds": worlds, "required_worlds": list(L.REQUIRED_WORLDS),
        "goals": list(L.GOALS), "replans": list(L.REPLANS), "checks": list(CHECKS),
        "policy": {"name": "e0-active-<goal>", "horizon_s": L.POLICY_HORIZON_S,
                   "waits": ["event sync_finished up to 10 s", "fixed 5 s"], "rule": "default",
                   "scheduler_to_horizon": "event_driven(%s), backoff 5 s x2 up to 60 s" % ", ".join(L.SCHEDULER_EVENTS)},
        "firings_per_uninterrupted_run": {"%s/%s" % k: v for k, v in sorted(firing.items())},
        "control": {"total": totals(controls), "by_world": aggregate(controls, ("world",))},
        "single": {"total": totals(single), "by_hook_world": aggregate(single, ("hook", "world")),
                   "by_hook": aggregate(single, ("hook",)), "by_world": aggregate(single, ("world",)),
                   "by_replan": aggregate(single, ("replan",))},
        "double": {"total": totals(double), "by_hook2_world": aggregate(double, ("hook2", "world")),
                   "by_hook2": aggregate(double, ("hook2",))},
        "sigkill": {"total": totals(sigkill), "by_hook_world": aggregate(sigkill, ("hook", "world")),
                    "by_hook": aggregate(sigkill, ("hook",)), "by_kill_mode": aggregate(sigkill, ("kill_mode",)),
                    "by_audit_before_recovery": aggregate(sigkill, ("audit_before_recovery",)),
                    "recover_failed": sum(1 for r in sigkill if r.get("recover_returncode") != 0)},
        "sigkill_double": {"total": totals(sigkill2), "by_hook2": aggregate(sigkill2, ("hook2",)),
                           "killed_twice": sum(1 for r in sigkill2 if r["kill_reached"] and r.get("kill2_reached"))},
        "untargeted": {"trials": len(untargeted), "killed": sum(r["kill_reached"] for r in untargeted),
                       "effects_per_child": n_effects, "workload_wall_s": measured,
                       "trials_with_violation": sum(nviol(r) > 0 for r in untargeted),
                       "violations": {c: sum(r["violations"][c] for r in untargeted) for c in CHECKS},
                       "max_taps_per_permit": max((r["max_taps_per_permit"] for r in untargeted), default=0),
                       "effects_total": sum(r["effects"] for r in untargeted),
                       "unresolved_at_kill_total": sum(r.get("unresolved_at_kill", 0) for r in untargeted),
                       "killed_mid_workload": sum(1 for r in untargeted if r["kill_reached"] and 0 < r.get("effects_at_kill", 0) < n_effects),
                       "dup": sum(r["dup"] for r in untargeted), "false_completion": sum(r["false_completion"] for r in untargeted),
                       "by_world": aggregate(untargeted, ("world",)),
                       "recover_failed": sum(1 for r in untargeted if r.get("recover_returncode") != 0)},
        "all_kill_trials": {"trials": len(single) + len(double) + len(sigkill) + len(sigkill2) + len(untargeted),
                            "trials_with_violation": sum(nviol(r) > 0 for r in single + double + sigkill + sigkill2 + untargeted),
                            "max_taps_per_permit": max(r["max_taps_per_permit"] for r in all_rows + untargeted)},
        "not_confirmed_at_horizon": {
            "trials": len(held),
            "status": sorted({str(r["status"]) for r in held}),
            "with_a_kill_between_permit_commit_and_tap": sum(1 for r in held if tapless in (r.get("hook"), r.get("hook2"))),
            "reissue_already_used": sum(1 for r in held if "terminal_absence" in r["attempt_authorities"]),
            "instances_in_world": sorted({r["instances"] for r in held}),
            "dup": sum(r["dup"] for r in held)},
        "dup_not_by_reissue": {"trials": len(other_dups),
                               "with_replan_created_effect": sum(1 for r in other_dups if r.get("replan_resolution") == "new")},
        "replan": {
            "same_key_reworded": {"trials": len(same_key),
                                  "merged_by_rule_1": sum(1 for r in same_key if r.get("replan_rule") == 1 and r.get("replan_same_effect")),
                                  "goal_unchanged": sum(1 for r in same_key if r.get("goal_recorded") == r["goal"]),
                                  "effects_max": max((r["effects"] for r in same_key), default=0)},
            "new_key_reformatted": {"trials": len(new_key),
                                    "suspected_same_rule_2": sum(1 for r in new_key if r.get("replan_rule") == 2),
                                    "new_effect_rule_3": len(new_effects),
                                    "new_effect_original_status": sorted({str(r.get("status")) for r in new_effects}),
                                    "new_effect_taps_added": sum(1 for r in new_effects if r["effects"] == 2),
                                    "new_effect_duplicates": sum(r["dup"] for r in new_effects)},
            "redo_on_consumed_permit": {"trials": len(redo_after_consumed),
                                        "dispatched": sum(1 for r in redo_after_consumed if r.get("redo_dispatched"))},
        },
        "stale_two_views": {
            "declared_shared": _stale_summary([r for r in stale if r["declare_shared"]]),
            "undeclared_control": _stale_summary([r for r in stale if not r["declare_shared"]])},
        "identical_legit": {"rows": legit,
                            "pairs_proposed_while_first_unresolved": sum(1 for r in legit if r["variant"] != "B_after_A_confirmed"),
                            "wrong_merges_rule_2": sum(1 for r in legit if r["resolution"] == "suspected_same"),
                            "silent_dispatch_refused": sum(1 for r in legit if r.get("silent_dispatch_refused")),
                            "resolved_by_user_split": sum(1 for r in legit if r.get("user_split_new_effect")),
                            "max_taps_per_permit": max(r["max_taps_per_permit"] for r in legit),
                            "violations": sum(sum(r["violations"].values()) for r in legit),
                            "false_completion_after_split": sum(r["false_completion"] for r in legit),
                            "confirmed_without_own_instance": sum(r["confirmed_without_own_instance"] for r in legit)},
        "negative_controls": negative,
        "wall_seconds": round(time.time() - t_start, 1),
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(os.path.dirname(args.out), "e0_trials.jsonl"), "w") as fh:
        for row in trials_log:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps({"all_kill_trials": result["all_kill_trials"], "negative_controls": {
        k: v["trials_with_violation"] for k, v in negative.items()}, "wall_seconds": result["wall_seconds"]}))
    return 0


def _stale_summary(rows):
    return {"trials": len(rows), "reissued": sum(1 for r in rows if r["reissued"]),
            "dup": sum(r["dup"] for r in rows), "violations": sum(sum(r["violations"].values()) for r in rows),
            "status": sorted({r["status"] for r in rows}), "max_taps_per_permit": max(r["max_taps_per_permit"] for r in rows)}


def _time_workload(n_effects):
    """Wall time of one uninterrupted workload child, to place random kills inside it."""
    import shutil
    import tempfile
    workdir = tempfile.mkdtemp(prefix="gx-e0t-")
    try:
        world_path = os.path.join(workdir, "world.db")
        L.make_world("applied_reply_lost", world_path).close()
        marker = os.path.join(workdir, "marker")
        proc = L._spawn(SCRIPT, "workload", store=os.path.join(workdir, "store.db"), world=world_path, goal="remote",
                        n=n_effects, marker=marker)
        while not os.path.exists(marker) and proc.poll() is None:
            time.sleep(0.001)
        t0 = time.time()
        proc.wait(timeout=300)
        proc.stderr.close()
        return time.time() - t0
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        sys.exit(L.child_entry(sys.argv[2:]))
    sys.exit(main())
