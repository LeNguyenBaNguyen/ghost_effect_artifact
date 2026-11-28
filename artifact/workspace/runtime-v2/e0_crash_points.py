#!/usr/bin/env python3
"""E0 v2: crash-point enumeration on the store, gateway, policy interpreter and scheduler.

    python3 e0_crash_points.py            # full run: results/e0.json, results/e0_trials.jsonl.gz (about 25 minutes on 2 cores)
    python3 e0_crash_points.py --quick    # a small sample (used while developing)

Relative to runtime/e0_crash_points.py: fourteen crash hooks instead of six, a sixth world in which
the reissue fails too, lifecycle scripts (abandon, user reissue, deadlines, a misbehaving agent), and
random-time SIGKILLs of a workload that also recovers.  The deliberately wrong runtimes are in
mutants_eval.py.  Everything runs against gx.simapp, a test double.  RESULTS.md is written from the
JSON by make_results.py.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import platform
import random
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import e0_lib as L  # noqa: E402
from gx.audit import CHECKS  # noqa: E402

SCRIPT = os.path.abspath(__file__)
V2_WORLDS = list(L.WORLDS) + list(L.MORE_WORLDS)


def nviol(r):
    return sum(r["violations"].values())


def aggregate(rows, keys):
    """Group trial rows and count what the invariant table reports."""
    table = {}
    for r in rows:
        key = tuple(r.get(k) for k in keys)
        cell = table.setdefault(key, {"trials": 0, "kills_reached": 0, "trials_with_violation": 0,
                                      "violations": {c: 0 for c in CHECKS}, "max_taps_per_permit": 0,
                                      "dup": 0, "dup_by_controller_reissue": 0, "dup_by_user_reissue": 0,
                                      "false_completion": 0, "abandoned_but_applied": 0, "status": {}})
        cell["trials"] += 1
        cell["kills_reached"] += int(bool(r.get("kill_reached"))) if r.get("kill2_reached") is None else int(
            bool(r.get("kill_reached")) and bool(r.get("kill2_reached")))
        cell["trials_with_violation"] += int(nviol(r) > 0)
        for c in CHECKS:
            cell["violations"][c] += r["violations"][c]
        cell["max_taps_per_permit"] = max(cell["max_taps_per_permit"], r["max_taps_per_permit"])
        for k in ("dup", "dup_by_controller_reissue", "dup_by_user_reissue", "false_completion", "abandoned_but_applied"):
            cell[k] += r.get(k, 0)
        cell["status"][str(r.get("status"))] = cell["status"].get(str(r.get("status")), 0) + 1
    return [dict(zip(keys, key), **cell) for key, cell in sorted(table.items(), key=lambda kv: [str(x) for x in kv[0]])]


def totals(rows):
    out = aggregate(rows, ())
    return out[0] if out else {"trials": 0, "trials_with_violation": 0, "kills_reached": 0, "max_taps_per_permit": 0,
                               "violations": {c: 0 for c in CHECKS}}


def smallest_failing(rows):
    """The failing trial with the fewest kills and the earliest firing, or None."""
    bad = [r for r in rows if nviol(r) > 0]
    if not bad:
        return None
    r = min(bad, key=lambda r: (r.get("hook2") is not None, r.get("k", 0), r.get("k2", 0)))
    return {k: r.get(k) for k in ("world", "goal", "hook", "k", "replan", "hook2", "k2", "script", "violations",
                                  "violation_messages")}


def _run(trial):
    return L.run_trial(trial)


def run_all(pool, trials, chunk=40):
    return list(pool.imap(_run, trials, chunksize=chunk)) if trials else []


def lifecycle_summary(rows):
    """Per script: what the lifecycle rules promise, counted over the trials."""
    out = {}
    for script in L.LIFECYCLE_SCRIPTS:
        mine = [r for r in rows if r.get("script") == script]
        if not mine:
            continue
        cell = {"trials": len(mine), "trials_with_violation": sum(nviol(r) > 0 for r in mine),
                "status": {}, "max_taps_per_permit": max(r["max_taps_per_permit"] for r in mine)}
        for r in mine:
            cell["status"][str(r["status"])] = cell["status"].get(str(r["status"]), 0) + 1
        if script.startswith("abandon"):
            gone = [r for r in mine if r["status"] == "ABANDONED"]
            cell.update(abandoned=len(gone), abandoned_still_in_pending=sum(1 for r in gone if r["in_pending"]),
                        dispatch_after_abandon=sum(1 for r in mine if r.get("dispatch_after_abandon")),
                        repropose_after_abandon_dispatchable=sum(1 for r in mine if r.get("repropose_after_abandon_dispatchable")),
                        abandoned_but_applied=sum(r["abandoned_but_applied"] for r in mine),
                        not_abandoned_status=sorted({str(r["status"]) for r in mine if r["status"] != "ABANDONED"}))
        if script.startswith("deadline"):
            expired = [r for r in mine if r["expired"]]
            cell.update(expired=len(expired), expired_open_at_end=sum(1 for r in expired if r["in_pending"]),
                        expired_confirmed_later=sum(1 for r in expired if r["status"] == "CONFIRMED"),
                        expired_open_not_in_pending=sum(1 for r in expired if r["status"] not in ("CONFIRMED", "ABANDONED")
                                                        and not r["in_pending"]),
                        expired_without_exactly_one_notice=sum(1 for r in expired if r["expiry_notices_in_queue"] != 1),
                        notices_never_delivered=sum(r["notices_never_delivered"] for r in mine),
                        notices_delivered_more_than_once=sum(1 for r in mine if r["notice_callbacks"] > r["notices_in_queue"]),
                        reissue_after_deadline=sum(r["reissue_after_deadline"] for r in mine),
                        reissued_before_deadline=sum(1 for r in mine if "terminal_absence" in r["attempt_authorities"]),
                        dup=sum(r["dup"] for r in mine))
        if script == "user_reissue":
            cell.update(user_attempts=sum(1 for r in mine if "user" in r["attempt_authorities"]),
                        dup_by_user_reissue=sum(r["dup_by_user_reissue"] for r in mine), dup=sum(r["dup"] for r in mine))
        if script == "agent_misuse":
            cell.update(trials_where_a_door_opened=sum(1 for r in mine if r.get("doors_opened")),
                        misuse_ran_on_open_effect=sum(1 for r in mine if r.get("doors_opened") is not None))
        out[script] = cell
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--sigkills-per-cell", type=int, default=8, help="SIGKILLs in every (hook, world) cell the hook fires in")
    ap.add_argument("--lifecycle-sigkills", type=int, default=30, help="SIGKILLs per lifecycle script")
    ap.add_argument("--double-sigkills-per-hook", type=int, default=10)
    ap.add_argument("--lifecycle-sigkills-per-hook", type=int, default=8)
    ap.add_argument("--lifecycle-double-sigkills-per-hook", type=int, default=4)
    ap.add_argument("--lifecycle-double", type=int, default=6000, help="sampled second-kill pairs with a lifecycle script")
    ap.add_argument("--untargeted", type=int, default=60)
    ap.add_argument("--chains", type=int, default=290, help="random-kill chains of the mixed workload")
    ap.add_argument("--kills-per-chain", type=int, default=4)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "e0.json"))
    args = ap.parse_args(argv)
    rng = random.Random(args.seed)
    worlds, hooks = V2_WORLDS, list(L.ENUM_HOOKS)
    t_start = time.time()
    if args.quick:
        args.sigkills_per_cell, args.lifecycle_sigkills, args.double_sigkills_per_hook = 1, 2, 1
        args.lifecycle_sigkills_per_hook, args.lifecycle_double_sigkills_per_hook = 1, 1
        args.lifecycle_double, args.untargeted, args.chains = 60, 4, 6
    trials_log = []

    def log(section, rows):
        for r in rows:
            row = {k: v for k, v in r.items() if k not in ("main_firings", "recovery_firings", "kills")
                   and not (k == "violation_messages" and not v)}
            row["section"] = section
            trials_log.append(row)

    def say(label, rows):
        print("%s: %d trials, %d with a violation (%.0fs)" % (label, len(rows), sum(nviol(r) > 0 for r in rows),
                                                              time.time() - t_start), flush=True)

    pool = Pool(args.workers)

    # ---- 0. controls: no kill ------------------------------------------------------------
    controls = run_all(pool, [L.Trial(w, g, None, 1, rp) for w in worlds for g in L.GOALS for rp in L.REPLANS])
    firing = {(r["world"], r["goal"]): r["main_firings"] for r in controls if r["replan"] == "none"}
    lc_controls = run_all(pool, [L.Trial(w, g, script=sc) for sc in L.LIFECYCLE_SCRIPTS for w in worlds for g in L.GOALS])
    lc_firing = {(r["script"], r["world"], r["goal"]): r["main_firings"] for r in lc_controls}
    log("control", controls)
    log("lifecycle_control", lc_controls)

    # ---- 1. one interruption, every firing of every hook, in process ------------------------
    plan = []
    for w in worlds:
        for g in L.GOALS:
            for h in hooks:
                ks = list(range(1, firing[(w, g)].get(h, 0) + 1))
                for k in (ks[:2] if args.quick else ks):
                    plan += [L.Trial(w, g, h, k, rp) for rp in L.REPLANS]
    single = run_all(pool, plan)
    rec_firings = {(r["world"], r["goal"], r["hook"], r["k"]): r["recovery_firings"] for r in single if r["replan"] == "none"}
    log("single", single)
    say("one interruption", single)

    # ---- 2. a second interruption during recovery, every pair, in process -------------------
    plan = []
    for (w, g, h, k), counts in rec_firings.items():
        for h2 in hooks:
            ks2 = list(range(1, counts.get(h2, 0) + 1))
            plan += [L.Trial(w, g, h, k, "none", h2, k2) for k2 in (ks2[:1] if args.quick else ks2)]
    double = run_all(pool, plan)
    log("double", double)
    say("second interruption", double)

    # ---- 3. lifecycle scripts: one interruption at every firing; a seeded sample of second interruptions
    plan = []
    for (sc, w, g), counts in lc_firing.items():
        for h in hooks:
            ks = list(range(1, counts.get(h, 0) + 1))
            plan += [L.Trial(w, g, h, k, "none", script=sc) for k in (ks[:1] if args.quick else ks)]
    lc_single = run_all(pool, plan)
    log("lifecycle_single", lc_single)
    say("lifecycle scripts, one interruption", lc_single)
    pairs = [(r["script"], r["world"], r["goal"], r["hook"], r["k"], h2, k2) for r in lc_single
             for h2 in hooks for k2 in range(1, r["recovery_firings"].get(h2, 0) + 1)]
    sample = rng.sample(pairs, min(args.lifecycle_double, len(pairs)))
    lc_double = run_all(pool, [L.Trial(w, g, h, k, "none", h2, k2, script=sc) for sc, w, g, h, k, h2, k2 in sample])
    log("lifecycle_double", lc_double)
    say("lifecycle scripts, second interruption (sample of %d pairs)" % len(pairs), lc_double)
    pool.close()
    pool.join()

    # ---- 4. real SIGKILL of a child process -------------------------------------------------
    cells = sorted({(k[2], k[0]) for k in rec_firings})                 # (hook, world) pairs in which the hook fires
    pool_keys = list(rec_firings)
    plans = []
    for h, w in cells:
        for _ in range(args.sigkills_per_cell):
            w_, g, h_, k = rng.choice([c for c in pool_keys if c[2] == h and c[0] == w])
            plans.append((L.Trial(w_, g, h_, k, rng.choice(L.REPLANS)), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        sigkill = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans))
    log("sigkill", sigkill)
    say("SIGKILL at a hook (%d killed)" % sum(bool(r["kill_reached"]) for r in sigkill), sigkill)

    lc_pool = [(r["script"], r["world"], r["goal"], r["hook"], r["k"]) for r in lc_single]
    plans = []
    for sc in L.LIFECYCLE_SCRIPTS:
        mine = [c for c in lc_pool if c[0] == sc]
        for _ in range(args.lifecycle_sigkills):
            sc_, w, g, h, k = rng.choice(mine)
            plans.append((L.Trial(w, g, h, k, "none", script=sc_), rng.choice(("self", "block")), rng.random() < 0.5))
    for h in hooks:                                         # and a fixed number at every hook, whatever the script
        mine = [c for c in lc_pool if c[3] == h]
        for _ in range(args.lifecycle_sigkills_per_hook if mine else 0):
            sc_, w, g, h_, k = rng.choice(mine)
            plans.append((L.Trial(w, g, h_, k, "none", script=sc_), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        lc_sigkill = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans))
    log("lifecycle_sigkill", lc_sigkill)
    say("SIGKILL with a lifecycle script (%d killed)" % sum(bool(r["kill_reached"]) for r in lc_sigkill), lc_sigkill)

    plans = []
    for h2 in hooks:                                        # two SIGKILLs with a lifecycle script, by the hook of the second
        mine = [c for c in pairs if c[5] == h2]
        for _ in range(args.lifecycle_double_sigkills_per_hook if mine else 0):
            sc_, w, g, h, k, h2_, k2 = rng.choice(mine)
            plans.append((L.Trial(w, g, h, k, "none", h2_, k2, script=sc_), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        lc_sigkill2 = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans))
    log("lifecycle_sigkill_double", lc_sigkill2)
    say("SIGKILL twice with a lifecycle script (%d killed twice)"
        % sum(bool(r["kill_reached"] and r.get("kill2_reached")) for r in lc_sigkill2), lc_sigkill2)

    doubles_pool = [(w, g, h, k, h2, k2) for (w, g, h, k), counts in rec_firings.items()
                    for h2 in hooks for k2 in range(1, counts.get(h2, 0) + 1)]
    plans2 = []
    for h2 in hooks:
        mine = [c for c in doubles_pool if c[4] == h2]
        for _ in range(args.double_sigkills_per_hook if mine else 0):
            w, g, h, k, h2_, k2 = rng.choice(mine)
            plans2.append((L.Trial(w, g, h, k, "none", h2_, k2), rng.choice(("self", "block")), rng.random() < 0.5))
    with ThreadPoolExecutor(args.workers) as ex:
        sigkill2 = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans2))
    log("sigkill_double", sigkill2)
    say("SIGKILL twice (%d killed twice)" % sum(bool(r["kill_reached"] and r.get("kill2_reached")) for r in sigkill2), sigkill2)

    # ---- 5. SIGKILL at a random time, not at a hook -----------------------------------------
    n_effects = 150
    measured = _time_workload(n_effects)
    uplans = [(rng.choice(list(L.WORLDS)), rng.choice(L.GOALS), rng.uniform(0.0, measured)) for _ in range(args.untargeted)]
    with ThreadPoolExecutor(args.workers) as ex:
        untargeted = list(ex.map(lambda p: L.run_untargeted_trial(p[0], p[1], n_effects, p[2], SCRIPT), uplans))
    log("untargeted", untargeted)
    say("SIGKILL at a random time, dispatch-only workload (%d killed)" % sum(r["kill_reached"] for r in untargeted), untargeted)

    # The mixed workload: recover, dispatch, policy, scheduler, user decisions, in rounds; chains of kills on one store.
    rounds, batch = 5, 6
    span = {}
    for w in worlds:
        t0 = time.time()
        L.run_mixed_chain(w, "remote", [], 1, SCRIPT, rounds, batch)
        span[w] = max(0.05, (time.time() - t0) - 0.12)        # minus interpreter start-up and the audits
    mplans = []
    for i in range(args.chains):
        w, g = worlds[i % len(worlds)], L.GOALS[(i // len(worlds)) % 2]
        mplans.append((w, g, [rng.uniform(0.0, span[w]) for _ in range(args.kills_per_chain)], args.seed + i))
    with ThreadPoolExecutor(args.workers) as ex:
        chains = list(ex.map(lambda p: L.run_mixed_chain(p[0], p[1], p[2], p[3], SCRIPT, rounds, batch), mplans))
    log("mixed_chain", chains)
    kills = [dict(k, world=c["world"], goal=c["goal"]) for c in chains for k in c["kills"]]
    landed = [k for k in kills if k["killed"]]
    by_phase, by_hook = {}, {}
    for k in landed:
        cell = by_phase.setdefault(k["phase"], {"kills": 0, "with_violation": 0})
        cell["kills"] += 1
        cell["with_violation"] += int(k["violations"] > 0)
        by_hook[str(k["last_hook"])] = by_hook.get(str(k["last_hook"]), 0) + 1
    say("SIGKILL at a random time, mixed workload (%d kills landed in %d chains)" % (len(landed), len(chains)), chains)

    # ---- 6. named cases ---------------------------------------------------------------------
    stale = [L.run_stale_views(d, h) for d in (True, False) for h in (None,) + L.HOOKS]
    legit = [L.run_identical_legit(v, h) for v in ("B_while_A_unresolved", "B_tap_lost")
             for h in (None, "before_permit_commit", "after_permit_commit_before_tap", "after_tap_before_observation")]
    legit.append(L.run_identical_legit("B_after_A_confirmed", None))

    # ---- summary ----------------------------------------------------------------------------
    replans = [r for r in single + sigkill if r.get("replan") != "none"]
    same_key = [r for r in replans if r["replan"] == "same_key_reworded"]
    new_key = [r for r in replans if r["replan"] == "new_key_reformatted"]
    new_effects = [r for r in new_key if r.get("replan_resolution") == "new"]
    redo_after_consumed = [r for r in replans if r.get("redo_status_before") not in (None, "PREPARED", "REISSUE_AUTHORIZED")
                           and r.get("replan_resolution") != "new"]
    hook_rows = single + double + sigkill + sigkill2                 # script "none", killed at a hook
    lc_rows = lc_single + lc_double + lc_sigkill + lc_sigkill2
    kill_rows = hook_rows + lc_rows
    held = [r for r in hook_rows if r["status"] != "CONFIRMED"]
    tapless = "after_permit_commit_before_tap"
    other_dups = [r for r in hook_rows if r["dup"] and not r["dup_by_controller_reissue"]]
    v1 = lambda rows, key="hook": [r for r in rows if r.get(key) in L.HOOKS and r["world"] in L.WORLDS
                                   and (key == "hook" or r.get("hook") in L.HOOKS)]
    all_trials = len(kill_rows) + len(untargeted) + len(landed)
    result = {
        "experiment": "E0 v2 crash-point enumeration (simulated app; see RESULTS.md for scope)",
        "seed": args.seed, "quick": args.quick,
        "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                        "platform": platform.platform(), "machine": platform.machine()},
        "hooks": hooks, "hooks_v1": list(L.HOOKS), "hooks_new": list(L.NEW_HOOKS), "worlds": worlds,
        "worlds_v1": list(L.WORLDS), "required_worlds": list(L.REQUIRED_WORLDS),
        "goals": list(L.GOALS), "replans": list(L.REPLANS), "scripts": list(L.SCRIPTS), "checks": list(CHECKS),
        "policy": {"name": "e0-active-<goal>", "horizon_s": L.POLICY_HORIZON_S,
                   "waits": ["event sync_finished up to 10 s", "fixed 5 s"], "rule": "default",
                   "scheduler_to_horizon": "event_driven(%s), backoff 5 s x2 up to 60 s" % ", ".join(L.SCHEDULER_EVENTS)},
        "firings_per_uninterrupted_run": {"%s/%s" % k: v for k, v in sorted(firing.items())},
        "control": {"total": totals(controls + lc_controls), "by_world": aggregate(controls, ("world",)),
                    "lifecycle": lifecycle_summary(lc_controls)},
        "single": {"total": totals(single), "by_hook_world": aggregate(single, ("hook", "world")),
                   "by_hook": aggregate(single, ("hook",)), "by_world": aggregate(single, ("world",)),
                   "by_replan": aggregate(single, ("replan",)), "smallest_failing": smallest_failing(single),
                   "v1_subset": totals(v1(single))},
        "double": {"total": totals(double), "by_hook2_world": aggregate(double, ("hook2", "world")),
                   "by_hook2": aggregate(double, ("hook2",)), "by_hook": aggregate(double, ("hook",)),
                   "smallest_failing": smallest_failing(double), "v1_subset": totals(v1(double, "hook2"))},
        "sigkill": {"total": totals(sigkill), "by_hook_world": aggregate(sigkill, ("hook", "world")),
                    "by_hook": aggregate(sigkill, ("hook",)), "by_kill_mode": aggregate(sigkill, ("kill_mode",)),
                    "by_audit_before_recovery": aggregate(sigkill, ("audit_before_recovery",)),
                    "per_cell": args.sigkills_per_cell, "cells": len(cells),
                    "recover_failed": sum(1 for r in sigkill if r.get("recover_returncode") != 0),
                    "smallest_failing": smallest_failing(sigkill)},
        "sigkill_double": {"total": totals(sigkill2), "by_hook2": aggregate(sigkill2, ("hook2",)),
                           "killed_twice": sum(1 for r in sigkill2 if r["kill_reached"] and r.get("kill2_reached")),
                           "smallest_failing": smallest_failing(sigkill2)},
        "lifecycle": {
            "single": {"total": totals(lc_single), "by_hook": aggregate(lc_single, ("hook",)),
                       "by_script": aggregate(lc_single, ("script",)), "smallest_failing": smallest_failing(lc_single)},
            "double": {"total": totals(lc_double), "by_hook2": aggregate(lc_double, ("hook2",)),
                       "by_script": aggregate(lc_double, ("script",)), "pairs_available": len(pairs),
                       "smallest_failing": smallest_failing(lc_double)},
            "sigkill": {"total": totals(lc_sigkill), "by_hook": aggregate(lc_sigkill, ("hook",)),
                        "by_script": aggregate(lc_sigkill, ("script",)),
                        "recover_failed": sum(1 for r in lc_sigkill if r.get("recover_returncode") != 0),
                        "smallest_failing": smallest_failing(lc_sigkill)},
            "sigkill_double": {"total": totals(lc_sigkill2), "by_hook2": aggregate(lc_sigkill2, ("hook2",)),
                               "killed_twice": sum(1 for r in lc_sigkill2 if r["kill_reached"] and r.get("kill2_reached")),
                               "smallest_failing": smallest_failing(lc_sigkill2)},
            "by_script": lifecycle_summary(lc_rows)},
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
        "mixed": {"chains": len(chains), "kills_per_chain": args.kills_per_chain, "rounds": rounds, "batch": batch,
                  "kills_planned": len(kills), "kills_landed": len(landed),
                  "kills_after_the_workload_ended": len(kills) - len(landed),
                  "by_phase": {p: by_phase.get(p, {"kills": 0, "with_violation": 0}) for p in L.MIXED_PHASES + ("startup",)
                               if p in by_phase or p != "startup"},
                  "by_last_hook": dict(sorted(by_hook.items())),
                  "kills_with_violation": sum(1 for k in landed if k["violations"] > 0),
                  "chains_with_violation": sum(nviol(c) > 0 for c in chains),
                  "violations": {c: sum(r["violations"][c] for r in chains) for c in CHECKS},
                  "max_taps_per_permit": max((c["max_taps_per_permit"] for c in chains), default=0),
                  "effects_total": sum(c["effects"] for c in chains), "taps_total": sum(c["taps"] for c in chains),
                  "open_effects_at_kill_total": sum(k.get("open_effects", 0) for k in landed),
                  "abandoned_total": sum(c["abandoned"] for c in chains), "expired_total": sum(c["expired"] for c in chains),
                  "final_run_failed": sum(1 for c in chains if c.get("final_returncode") != 0),
                  "dup": sum(c["dup"] for c in chains), "dup_by_controller_reissue": sum(c["dup_by_controller_reissue"] for c in chains),
                  "dup_by_user_reissue": sum(c["dup_by_user_reissue"] for c in chains),
                  "false_completion": sum(c["false_completion"] for c in chains),
                  "abandoned_but_applied": sum(c["abandoned_but_applied"] for c in chains),
                  "by_world": aggregate(chains, ("world",)), "workload_span_s": span,
                  "smallest_failing": next(({"world": c["world"], "goal": c["goal"], "seed": c["seed"],
                                             "kills": c["kills"], "messages": c["violation_messages"]}
                                            for c in sorted(chains, key=lambda c: len(c["kills"])) if nviol(c) > 0), None)},
        "all_kill_trials": {"trials": all_trials,
                            "trials_with_violation": sum(nviol(r) > 0 for r in kill_rows + untargeted)
                            + sum(1 for k in landed if k["violations"] > 0)
                            # a chain whose violation showed only in its final audit counts once
                            + sum(1 for c in chains if nviol(c) > 0 and not any(k["violations"] > 0 for k in c["kills"])),
                            "at_hooks_in_process": len(single) + len(double) + len(lc_single) + len(lc_double),
                            "at_hooks_sigkill": len(sigkill) + len(sigkill2) + len(lc_sigkill) + len(lc_sigkill2),
                            "random_time_sigkill": len(untargeted) + len(landed),
                            "max_taps_per_permit": max([r["max_taps_per_permit"] for r in kill_rows + untargeted + chains
                                                        + controls + lc_controls])},
        "per_invariant": {"at_hooks": {c: sum(r["violations"][c] for r in kill_rows) for c in CHECKS},
                          "random_time": {c: sum(r["violations"][c] for r in untargeted + chains) for c in CHECKS}},
        "not_confirmed_at_horizon": {
            "trials": len(held),
            "status": sorted({str(r["status"]) for r in held}),
            "in_reissue_fails_too_world": sum(1 for r in held if r["world"] in L.MORE_WORLDS),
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
        "wall_seconds": round(time.time() - t_start, 1), "workers": args.workers,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with gzip.open(os.path.join(os.path.dirname(args.out), os.path.basename(args.out).replace(".json", "_trials.jsonl.gz")),
                   "wt") as fh:
        for row in trials_log:
            fh.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps({"all_kill_trials": result["all_kill_trials"], "mixed_by_phase": result["mixed"]["by_phase"],
                      "wall_seconds": result["wall_seconds"]}))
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
