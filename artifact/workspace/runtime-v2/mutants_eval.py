#!/usr/bin/env python3
"""Sensitivity of the audit: every mutant of mutants.py on one fixed grid of trials.

    python3 mutants_eval.py            # results/mutants.json (about 15 minutes on 2 cores)
    python3 mutants_eval.py --quick

The grid is the same for every mutant and for the unmutated runtime (the control):

    script "none"       6 worlds x 2 goals x 3 replans x (no kill + the first firing of every hook that fires)
    9 lifecycle scripts 6 worlds x 2 goals x            (no kill + the first firing of every hook that fires)

The firing lists come from the unmutated runtime.  For each trial of a mutant we record

    executed   the mutated code path ran at least once in the runtime under test (mutlog.hit; for a
               store fault, counted after its transaction committed)
    flagged    some audit of the trial (after each restart and at the end) reported a violation

The sensitivity criterion is: a trial exercises a mutant if and only if `executed`.  The figure to
quote is flagged-and-executed / executed.  Trials that executed the mutated path and were not flagged
are audit misses; the smallest one is kept for each mutant.  Two audits are run on every trial: the
one E0 uses (tap times available, world and store on one clock) and the same without tap times
(what a rig without a shared clock can do).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from multiprocessing import Pool

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import e0_lib as L  # noqa: E402
import gx  # noqa: E402
import mutants as M  # noqa: E402
import mutlog  # noqa: E402
from gx.audit import CHECKS  # noqa: E402

WORLDS = list(L.WORLDS) + list(L.MORE_WORLDS)


ALT_AUDITS = {"no_tap_times": {"tap_times": False}, "no_predecessor_check": {"predecessor_check": False}}


def run_one(job):
    name, keep_schema, trial = job
    rt = gx if name is None else M.build(name, keep_schema)
    mutlog.reset()
    try:
        r = L.run_trial(trial, rt=rt, alt_audits=ALT_AUDITS)
    except BaseException as exc:                 # the mutated runtime fell over (for example on a schema constraint)
        return {"trial": trial.key(), "hits": mutlog.HITS, "aborted": type(exc).__name__, "message": str(exc)[:160]}
    return {"trial": trial.key(), "hits": mutlog.HITS, "aborted": None,
            "violations": r["violations"], "violations_no_tap_times": r["violations_alt"]["no_tap_times"],
            "violations_no_predecessor_check": r["violations_alt"]["no_predecessor_check"],
            "messages": r["violation_messages"][:2], "kill_reached": r.get("kill_reached"), "status": r.get("status"),
            "status_after_kill": r.get("status_after_kill"),
            "max_taps_per_permit": r["max_taps_per_permit"], "main_firings": r["main_firings"] if name is None else None}


def grid(pool, quick=False):
    """The trial grid, from the firings of the unmutated runtime."""
    base = [L.Trial(w, g, None, 1, rp) for w in WORLDS for g in L.GOALS for rp in L.REPLANS]
    base += [L.Trial(w, g, script=sc) for sc in L.LIFECYCLE_SCRIPTS for w in WORLDS for g in L.GOALS]
    rows = pool.map(run_one, [(None, False, t) for t in base], chunksize=20)
    trials = list(base)
    for row in rows:
        t = row["trial"]
        hooks = [h for h in L.ENUM_HOOKS if row["main_firings"].get(h, 0) > 0]
        for h in (hooks[:3] if quick else hooks):
            trials.append(L.Trial(t["world"], t["goal"], h, 1, t["replan"], script=t["script"]))
    return trials


def summarise(name, rows, trials):
    done = [r for r in rows if r["aborted"] is None]
    nv = lambda r, key="violations": sum(r[key].values())
    executed = [r for r in done if r["hits"] > 0]
    flagged = [r for r in executed if nv(r) > 0]
    missed = [r for r in executed if nv(r) == 0]
    own = M.MUTANTS[name]["invariant"] if name else None
    by_check = {c: sum(1 for r in flagged if r["violations"][c] > 0) for c in CHECKS}
    smallest = None
    if missed:
        r = min(missed, key=lambda r: (r["trial"]["hook"] is not None, r["trial"]["script"] != "none",
                                       r["trial"]["replan"] != "none", str(sorted(r["trial"].items()))))
        smallest = {k: r["trial"][k] for k in ("world", "goal", "hook", "k", "replan", "script")}
        smallest["hits"] = r["hits"]
    missed_by = {}
    for r in missed:
        key = "no kill" if r["trial"]["hook"] is None else "kill at " + r["trial"]["hook"]
        missed_by[key] = missed_by.get(key, 0) + 1
    return {
        "invariant": own, "about": M.MUTANTS[name]["about"] if name else "the unmutated runtime",
        "removes_schema_constraint": M.MUTANTS[name].get("removes") if name else None,
        "trials": len(trials), "aborted": len(rows) - len(done),
        "aborted_kinds": sorted({r["aborted"] for r in rows if r["aborted"]}),
        "executed": len(executed), "flagged": len(flagged), "missed": len(missed),
        "flagged_without_tap_times": sum(1 for r in executed if nv(r, "violations_no_tap_times") > 0),
        "flagged_without_predecessor_check": sum(1 for r in executed if nv(r, "violations_no_predecessor_check") > 0),
        "aborted_after_executing": sum(1 for r in rows if r["aborted"] is not None and r["hits"] > 0),
        "flagged_by_own_check": sum(1 for r in flagged if own and r["violations"][own] > 0),
        "flagged_by_check": by_check,
        "flagged_but_not_executed": sum(1 for r in done if r["hits"] == 0 and nv(r) > 0),
        "executed_in_trials_without_a_kill": sum(1 for r in executed if r["trial"]["hook"] is None),
        "flagged_in_trials_without_a_kill": sum(1 for r in flagged if r["trial"]["hook"] is None),
        "missed_by_kill": dict(sorted(missed_by.items())),
        "missed_final_status": {s: sum(1 for r in missed if str(r.get("status")) == s) for s in sorted({str(r.get("status")) for r in missed})},
        "missed_status_right_after_the_kill": {s: sum(1 for r in missed if "/".join(r.get("status_after_kill") or []) == s)
                                               for s in sorted({"/".join(r.get("status_after_kill") or []) for r in missed})},
        "smallest_missed_trial": smallest,
        "example_message": next((r["messages"][0] for r in flagged if r["messages"]), None),
        "max_taps_per_permit": max((r["max_taps_per_permit"] for r in done), default=0),
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default=None, help="comma-separated mutant names")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "mutants.json"))
    ap.add_argument("--merge", nargs="+", default=None, help="result files of partial runs to join into --out")
    args = ap.parse_args(argv)
    if args.merge:
        return merge(args.merge, args.out)
    t0 = time.time()
    names = args.only.split(",") if args.only else list(M.MUTANTS)
    for name in names:                      # every patch must apply before anything is measured
        M.build(name)
    with Pool(args.workers) as pool:
        trials = grid(pool, args.quick)
        result = {"grid": {"trials": len(trials), "worlds": WORLDS, "goals": list(L.GOALS), "scripts": list(L.SCRIPTS),
                           "kills": "no kill, and the first firing of every hook that fires in the unmutated run",
                           "without_a_kill": sum(1 for t in trials if t.hook is None)},
                  "criterion": "a trial exercises a mutant iff the mutated code path executed in it (instrumented)",
                  "mutants": {}, "schema_kept": {}}
        rows = pool.map(run_one, [(None, False, t) for t in trials], chunksize=25)
        control = summarise(None, rows, trials)
        control["trials_flagged"] = sum(1 for r in rows if r["aborted"] is None and sum(r["violations"].values()) > 0)
        result["control_unmutated"] = control
        print("control: %d trials, %d flagged, %d aborted (%.0fs)" % (len(trials), control["trials_flagged"], control["aborted"],
                                                                      time.time() - t0), flush=True)
        for name in names:
            rows = pool.map(run_one, [(name, False, t) for t in trials], chunksize=25)
            cell = summarise(name, rows, trials)
            result["mutants"][name] = cell
            print("%-32s executed %4d  flagged %4d  missed %4d  (no tap times: %4d)  aborted %d  (%.0fs)" % (
                name, cell["executed"], cell["flagged"], cell["missed"], cell["flagged_without_tap_times"], cell["aborted"],
                time.time() - t0), flush=True)
            if M.MUTANTS[name].get("schema"):
                # The same fault with the schema constraint left in place: how often does the store itself stop it?
                sub = trials
                rows = pool.map(run_one, [(name, True, t) for t in sub], chunksize=25)
                result["schema_kept"][name] = {
                    "constraint": M.MUTANTS[name]["removes"], "trials": len(sub),
                    "stopped_by_the_schema": sum(1 for r in rows if r["aborted"] == "IntegrityError"),
                    "other_aborts": sum(1 for r in rows if r["aborted"] not in (None, "IntegrityError")),
                    "executed": sum(1 for r in rows if r["aborted"] is None and r["hits"] > 0),
                    "executed_and_flagged": sum(1 for r in rows if r["aborted"] is None and r["hits"] > 0
                                                and sum(r["violations"].values()) > 0)}
    result["wall_seconds"] = round(time.time() - t0, 1)
    return write(result, args.out)


def write(result, out):
    result["mutants"] = {name: result["mutants"][name] for name in M.MUTANTS if name in result["mutants"]}
    per_inv = {}
    for name, cell in result["mutants"].items():
        inv = name.split("_")[0]
        t = per_inv.setdefault(inv, {"mutants": 0, "executed": 0, "flagged": 0, "missed": 0})
        t["mutants"] += 1
        for k in ("executed", "flagged", "missed"):
            t[k] += cell[k]
    result["by_group"] = per_inv
    result["totals"] = {"mutants": len(result["mutants"]),
                        "mutants_with_a_miss": sorted(n for n, c in result["mutants"].items() if c["missed"] > 0),
                        "mutants_never_executed": sorted(n for n, c in result["mutants"].items() if c["executed"] == 0),
                        "executed": sum(c["executed"] for c in result["mutants"].values()),
                        "flagged": sum(c["flagged"] for c in result["mutants"].values()),
                        "missed": sum(c["missed"] for c in result["mutants"].values())}
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(json.dumps(result["totals"]))
    return 0


def merge(paths, out):
    """Join the results of runs that each covered some of the mutants (`--only`).  The grid and the
    control are deterministic and must be identical in every part."""
    parts = []
    for path in paths:
        with open(path) as fh:
            parts.append(json.load(fh))
    result = parts[0]
    for part in parts[1:]:
        same = lambda c: (c["trials"], c["trials_flagged"], c["aborted"], c["executed"])
        if part["grid"] != result["grid"] or same(part["control_unmutated"]) != same(result["control_unmutated"]):
            raise SystemExit("the parts were not run on the same grid")
        result["mutants"].update(part["mutants"])
        result["schema_kept"].update(part["schema_kept"])
        result["wall_seconds"] = round(result["wall_seconds"] + part["wall_seconds"], 1)
    result["run_in_parts"] = len(parts)
    return write(result, out)


if __name__ == "__main__":
    sys.exit(main())
