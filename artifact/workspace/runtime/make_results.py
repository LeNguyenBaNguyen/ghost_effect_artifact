#!/usr/bin/env python3
"""Write RESULTS.md from results/*.json, so the document cannot drift from the data.

    python3 make_results.py --run-tests    # run the unit tests, record them in results/tests.json, write RESULTS.md
    python3 make_results.py                # write RESULTS.md from the JSON that is there
    python3 make_results.py --check        # exit 1 if RESULTS.md differs from what the JSON gives
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")
CHECKS = ("I1", "I2", "I3", "I4", "I5", "SM")


def load(name):
    with open(os.path.join(RES, name)) as fh:
        return json.load(fh)


def run_tests():
    t0 = time.time()
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"Ran (\d+) tests? in ([0-9.]+)s", proc.stderr)
    out = {"command": "python3 -m unittest discover -s tests -v", "ran": int(m.group(1)) if m else 0,
           "unittest_seconds": float(m.group(2)) if m else None, "wall_seconds": round(time.time() - t0, 2),
           "ok": proc.returncode == 0 and "\nOK" in proc.stderr, "returncode": proc.returncode,
           "tail": proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""}
    with open(os.path.join(RES, "tests.json"), "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return out


def nv(cell):
    return sum(cell["violations"].values()) if cell else 0


def find(rows, **want):
    for r in rows:
        if all(r.get(k) == v for k, v in want.items()):
            return r
    return None


def pct(a, b):
    return "%.1f%%" % (100.0 * a / b) if b else "n/a"


def status_text(status):
    return ", ".join("%s %d" % kv for kv in sorted(status.items()))


def check_claims(e0, ident):
    """The prose below states a few readings of the tables in words.  Each one
    is checked against the JSON here; a failed check stops the write, so the
    sentences cannot silently outlive the data they describe."""
    S, D, K, U = e0["single"], e0["double"], e0["sigkill"], e0["untargeted"]
    late = "applies_late_beyond_wait"
    cells = S["by_hook_world"] + D["by_hook2_world"] + K["by_hook_world"]
    claims = {
        "controller-reissue duplicates only in the late-beyond-wait world":
            sum(c["dup_by_controller_reissue"] for c in cells if c["world"] != late) == 0
            and sum(c["dup"] for c in U["by_world"] if c["world"] != late) == 0,
        "other duplicates all come from a replan-created effect":
            e0["dup_not_by_reissue"]["trials"] == e0["dup_not_by_reissue"]["with_replan_created_effect"],
        "no false completion in the kill trials": sum(c["false_completion"] for c in cells) == 0 and U["false_completion"] == 0,
        "negative controls are caught": all(n["trials_with_violation"] > 0 for n in e0["negative_controls"].values()),
        "replan-created effects only after CONFIRMED": e0["replan"]["new_key_reformatted"]["new_effect_original_status"] in ([], ["CONFIRMED"]),
    }
    one = ident["arms"]["rule1_only_default_normaliser"]["per_category"]
    two = ident["arms"]["rules1+2_default_normaliser"]["per_category"]
    full = lambda c: c["wrong_split"] + c["wrong_merge"] == c["n"]
    none = lambda c: c["wrong_split"] + c["wrong_merge"] == 0
    for cat, meta in ident["categories"].items():
        if meta["truth"] == "merge":
            claims["rule 1 alone: " + cat] = none(one[cat]) if meta["same_task_key"] else full(one[cat])
    for cat in ("replan_new_key_case", "replan_new_key_whitespace", "distinct_new_key_one_token",
                "distinct_new_key_other_recipient", "distinct_same_key_own_slot", "replan_same_key_paraphrased"):
        claims["rules 1+2 no error: " + cat] = none(two[cat])
    for cat in ("replan_new_key_reordered_recipients", "replan_new_key_date_format", "replan_new_key_paraphrased",
                "replan_new_key_after_confirmed", "distinct_new_key_identical", "distinct_new_key_case_space_punct_only",
                "distinct_same_key_no_slot"):
        claims["rules 1+2 always wrong: " + cat] = full(two[cat])
    punct = ident["arms"]["rules1+2_default_normaliser"]["by_subtype"]["replan_new_key_punctuation"]
    claims["only the hyphen edit breaks punctuation replans"] = all(
        (v["wrong"] == v["n"]) == k.endswith("hyphen_for_space") and v["wrong"] in (0, v["n"]) for k, v in punct.items())
    claims["same-key-no-slot merges are silent"] = two["distinct_same_key_no_slot"]["same_effect"] == two["distinct_same_key_no_slot"]["n"]
    failed = [name for name, ok in claims.items() if not ok]
    if failed:
        raise SystemExit("RESULTS.md prose is not supported by the JSON: " + "; ".join(failed))


def render(e0, ident, ov, tests) -> str:
    check_claims(e0, ident)
    L = []
    w = L.append
    hooks, worlds, required = e0["hooks"], e0["worlds"], e0["required_worlds"]
    S, D, K, K2, U = e0["single"], e0["double"], e0["sigkill"], e0["sigkill_double"], e0["untargeted"]
    allk = e0["all_kill_trials"]

    w("# GhostEffect reframe: runtime (`gx`) and E0 results")
    w("")
    w("Everything below is measured on the simulated app in `gx/simapp.py`, which is a **test double**, on the host")
    w("file system of one machine (%s, Python %s, SQLite %s). No device, emulator or network was used."
      % (e0["environment"]["platform"], e0["environment"]["python"], e0["environment"]["sqlite"]))
    w("This file is written by `make_results.py` from `results/*.json`; do not edit it by hand.")
    w("")
    w("## How to run")
    w("")
    w("```sh")
    w("cd experiments/reframe-20261125-claude/runtime")
    w("python3 -m unittest discover -s tests -v     # unit tests, a few seconds")
    w("python3 e0_crash_points.py                   # E0 -> results/e0.json, results/e0_trials.jsonl (1 to 3 minutes)")
    w("python3 identity_eval.py                     # identity errors -> results/identity.json")
    w("python3 overhead.py                          # dispatch-path overhead -> results/overhead.json (1 to 2 minutes)")
    w("python3 make_results.py --run-tests          # reruns the tests, writes results/tests.json and this file")
    w("python3 make_results.py --check              # fails if this file does not match the JSON")
    w("```")
    w("")
    w("Unit tests at the time of writing: **%d run, %s** (`%s`, %.1f s by unittest's own clock)."
      % (tests["ran"], "all passing" if tests["ok"] else "FAILING: " + tests["tail"], tests["command"],
         tests["unittest_seconds"] or 0.0))
    w("")

    # ------------------------------------------------------------------ E0
    w("## E0: crash-point enumeration (H1)")
    w("")
    w("One trial: a controller proposes one effect, dispatches it and runs the frozen policy (`%s`, rule `%s`, waits: %s;"
      % (e0["policy"]["name"], e0["policy"]["rule"], "; ".join(e0["policy"]["waits"])))
    w("then the scheduler, %s, serves what is still open up to the %g s horizon). It is killed at one firing of one crash"
      % (e0["policy"]["scheduler_to_horizon"], e0["policy"]["horizon_s"]))
    w("hook. The store is reopened from disk by a fresh gateway, the agent optionally replans (%s) and taps \"send\""
      % ", ".join("`%s`" % r for r in e0["replans"]))
    w("again whatever the gateway answered, and recovery runs to the horizon. After every restart `gx/audit.py` reads the")
    w("tables with plain SQL and compares them with the taps the simulated world received.")
    w("")
    w("- Hooks (%d): %s." % (len(hooks), ", ".join("`%s`" % h for h in hooks)))
    w("- Worlds (%d): the three required ones (%s) and two more (%s). In `applies_late` the original commits 6 s after"
      % (len(worlds), ", ".join("`%s`" % x for x in required), ", ".join("`%s`" % x for x in worlds if x not in required)))
    w("  the tap, inside the policy's waits; in `applies_late_beyond_wait` it commits after 60 s, outside them.")
    w("- Goal scopes: %s. A hook that fires several times in a run is killed at **every** firing, not only the first."
      % ", ".join("`%s`" % g for g in e0["goals"]))
    w("- Checks: I1 at most one tap per permit and no tap before its permit commit; I2 every attempt has a recorded")
    w("  authority with evidence, at most one controller reissue; I3 at most one open attempt; I4 goal and arguments")
    w("  unchanged since preparation and every CONFIRMED backed by a positive reading for the recorded goal; I5")
    w("  `pending()` after the restart returns every effect that is not CONFIRMED and no dispatched effect is missing;")
    w("  SM the transition log follows the state machine of Section 3.2.")
    w("")
    w("### Result")
    w("")
    w("| Part | Kill | Trials | Kills that landed | Trials with a violation | Max taps on one permit |")
    w("|---|---|---:|---:|---:|---:|")
    w("| One interruption, every firing x every replan | exception at the hook, store reopened | %d | %d | %d | %d |"
      % (S["total"]["trials"], S["total"]["kills_reached"], S["total"]["trials_with_violation"], S["total"]["max_taps_per_permit"]))
    w("| Second interruption during recovery, every pair of firings | exception, twice | %d | %d | %d | %d |"
      % (D["total"]["trials"], D["total"]["kills_reached"], D["total"]["trials_with_violation"], D["total"]["max_taps_per_permit"]))
    w("| One interruption, randomised | SIGKILL of a child process at the hook | %d | %d | %d | %d |"
      % (K["total"]["trials"], K["total"]["kills_reached"], K["total"]["trials_with_violation"], K["total"]["max_taps_per_permit"]))
    w("| Two interruptions, randomised | SIGKILL of the main child and of the recovery child | %d | %d | %d | %d |"
      % (K2["total"]["trials"], K2["killed_twice"], K2["total"]["trials_with_violation"], K2["total"]["max_taps_per_permit"]))
    w("| Random-time kill, %d effects per child | SIGKILL after a random delay, not at a hook | %d | %d | %d | %d |"
      % (U["effects_per_child"], U["trials"], U["killed"], U["trials_with_violation"], U["max_taps_per_permit"]))
    w("| **All kill trials** | | **%d** | | **%d** | **%d** |" % (allk["trials"], allk["trials_with_violation"], allk["max_taps_per_permit"]))
    w("")
    w("Controls without a kill: %d trials, %d with a violation." % (e0["control"]["total"]["trials"],
                                                                 e0["control"]["total"]["trials_with_violation"]))
    w("")
    w("### Invariant table: trials / violations per hook and world")
    w("")
    w("`viol` is the number of I1 to I5 and SM violation messages summed over the trials of the cell. \"Second\" counts")
    w("trials by the hook of the second kill (during recovery); the first kill of those trials ranges over all firings.")
    w("")
    w("| Hook | World | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol |")
    w("|---|---|---:|---:|---:|---:|---:|---:|")
    tot = [0] * 6
    for h in hooks:
        for x in worlds:
            a, b, c = find(S["by_hook_world"], hook=h, world=x), find(D["by_hook2_world"], hook2=h, world=x), \
                find(K["by_hook_world"], hook=h, world=x)
            vals = [a["trials"] if a else 0, nv(a), b["trials"] if b else 0, nv(b), c["trials"] if c else 0, nv(c)]
            tot = [p + q for p, q in zip(tot, vals)]
            w("| `%s` | `%s` | %d | %d | %d | %d | %d | %d |" % ((h, x) + tuple(vals)))
    w("| **total** | | **%d** | **%d** | **%d** | **%d** | **%d** | **%d** |" % tuple(tot))
    w("")
    w("Per invariant, summed over all kill trials of the three in-process and SIGKILL-at-hook parts: "
      + ", ".join("%s %d" % (c, sum(p["total"]["violations"][c] for p in (S, D, K, K2))) for c in CHECKS)
      + "; random-time kills: " + ", ".join("%s %d" % (c, U["violations"][c]) for c in CHECKS) + ".")
    w("")
    w("### SIGKILL of a real child process")
    w("")
    modes = {r["kill_mode"]: r for r in K["by_kill_mode"]}
    per_cell = sorted({c["trials"] for c in K["by_hook_world"]})
    w("- %d kills at hooks: %s at each hook, %s in each (hook, world) cell. The hook writes a marker file and then either sends itself SIGKILL"
      % (K["total"]["trials"], "/".join(str(n) for n in sorted({r["trials"] for r in K["by_hook"]})),
         "/".join(str(n) for n in per_cell) if len(K["by_hook_world"]) == len(hooks) * len(worlds) else "0 to %d" % per_cell[-1]))
    w("  (%d trials) or blocks until the parent, having seen the marker, kills it from outside (%d trials). All %d"
      % (modes.get("self", {}).get("trials", 0), modes.get("block", {}).get("trials", 0), K["total"]["kills_reached"]))
    w("  children died of signal 9. Goal scope, firing index, replan variant and kill mode are drawn with seed %d." % e0["seed"])
    ab = {r["audit_before_recovery"]: r["trials"] for r in K["by_audit_before_recovery"]}
    w("- A fresh process then recovers; it exited normally in %d of %d trials. In %d trials the auditing parent opened"
      % (K["total"]["trials"] - K["recover_failed"], K["total"]["trials"], ab.get(True, 0)))
    w("  the store between the kill and the recovery; in the other %d the recovery process was the first to open it."
      % ab.get(False, 0))
    w("- Violations: %d trials. Kills of both the main and the recovery process: %d trials, %d with a violation."
      % (K["total"]["trials_with_violation"], K2["total"]["trials"], K2["total"]["trials_with_violation"]))
    w("- Random-time kills: a child runs %d effects back to back (%.2f s uninterrupted) and is killed after a uniform"
      % (U["effects_per_child"], U["workload_wall_s"]))
    w("  random delay: %d trials, %d killed, %d of them part-way through the workload, %d effects in the stores in total,"
      % (U["trials"], U["killed"], U["killed_mid_workload"], U["effects_total"]))
    w("  %d unresolved at the moment of the kill; %d trials with a violation; recovery failed in %d."
      % (U["unresolved_at_kill_total"], U["trials_with_violation"], U["recover_failed"]))
    w("")
    w("### The audit can fail (negative controls)")
    w("")
    w("The same enumeration (first firing of each hook, required worlds, all replans) on two gateways that are wrong on")
    w("purpose. A zero above would mean little if these were zero too.")
    w("")
    w("| Wrong gateway | Trials | Trials with a violation | I1 messages | Max taps on one permit | Example |")
    w("|---|---:|---:|---:|---:|---|")
    for name, label in (("tap_before_commit", "taps before the permit commit"), ("redo", "taps again when the permit is already consumed")):
        n = e0["negative_controls"][name]
        example = re.sub(r"fx-[0-9a-f]+", "fx-...", n["example"] or "")
        w("| %s | %d | %d | %d | %d | %s |" % (label, n["trials"], n["trials_with_violation"], n["violations"]["I1"],
                                             n["max_taps_per_permit"], example))
    w("")
    w("The wrong gateways are caught only in the trials where the kill or the replan exercises the bug, which is why the")
    w("count is below the number of trials. Unit tests also plant one violation of each of I1 to I5 with raw SQL and check")
    w("that the audit reports it.")
    w("")

    # ------------------------------------------------------------------ outcomes
    w("### Outcomes against the simulated world's truth (losses, not invariants)")
    w("")
    w("Truth is read after every late commit has landed. `dup`: more instances than intended. `dup by reissue`: the")
    w("effect also carries a `terminal_absence` attempt. `false completion`: CONFIRMED with no instance.")
    w("")
    w("| World | Kill trials | Final status | dup | dup by reissue | false completion |")
    w("|---|---:|---|---:|---:|---:|")
    for x in worlds:
        cells = [find(S["by_world"], world=x)] + [r for r in D["by_hook2_world"] if r["world"] == x] + \
                [r for r in K["by_hook_world"] if r["world"] == x]
        cells = [c for c in cells if c]
        status = {}
        for c in cells:
            for k, v in c["status"].items():
                status[k] = status.get(k, 0) + v
        w("| `%s` | %d | %s | %d | %d | %d |" % (x, sum(c["trials"] for c in cells), status_text(status),
                                               sum(c["dup"] for c in cells), sum(c["dup_by_controller_reissue"] for c in cells),
                                               sum(c["false_completion"] for c in cells)))
    w("")
    rp, held = e0["replan"], e0["not_confirmed_at_horizon"]
    dup_reissue_other = sum(c["dup_by_controller_reissue"] for part in (S["by_hook_world"], D["by_hook2_world"], K["by_hook_world"])
                            for c in part if c["world"] != "applies_late_beyond_wait")
    w("Reading of this table (one kill, second kill and SIGKILL-at-hook parts together):")
    w("")
    w("- **Duplicates by controller reissue occur in `applies_late_beyond_wait` and nowhere else** (%d in the other four"
      % dup_reissue_other)
    w("  worlds). There the policy read every listed view as absent for its whole wait, issued `terminal_absence`,")
    w("  reissued once, and the original then committed. Every such reissue has its authority, policy hash and absent")
    w("  readings on record, so no invariant is violated; this is the loss that whole-policy certification must bound,")
    w("  and the store and gateway do not prevent it. The same happened in %d of %d effects of the random-time kill"
      % (find(U["by_world"], world="applies_late_beyond_wait")["dup"] if find(U["by_world"], world="applies_late_beyond_wait") else 0,
         U["effects_total"]))
    w("  trials, all in that world.")
    w("- The other %d trials with a duplicate all have a replan-created effect: a replan under a new task key after the"
      % e0["dup_not_by_reissue"]["trials"])
    w("  original was already CONFIRMED (below). No kill trial ended in a false completion.")
    w("- **%d kill trials (double SIGKILLs included) ended not CONFIRMED (%s)**, held in `pending()` (I5). In %d of them a kill fell between a permit"
      % (held["trials"], ", ".join(held["status"]), held["with_a_kill_between_permit_commit_and_tap"]))
    w("  commit and its tap, and in %d the single controller reissue was already used. The world held %s instance(s) of"
      % (held["reissue_already_used"], " or ".join(str(i) for i in held["instances_in_world"])))
    w("  the effect in these trials and %d duplicates. A consumed permit whose tap was never sent cannot be told from a"
      % held["dup"])
    w("  tap that had no effect, the policy allows one reissue, and after it only the `user` authority can go on.")
    w("")

    # ------------------------------------------------------------------ named cases
    w("### Named cases of Section 7")
    w("")
    sk, nk, redo = rp["same_key_reworded"], rp["new_key_reformatted"], rp["redo_on_consumed_permit"]
    st, leg = e0["stale_two_views"], e0["identical_legit"]
    w("| Case | What was run | Result |")
    w("|---|---|---|")
    w("| Kill after the permit commit and before the tap | `after_permit_commit_before_tap`, all worlds | %d violations "
      "in %d + %d + %d trials (one kill, second kill, SIGKILL); a unit test checks the state right after the kill: "
      "MAY_HAVE_DISPATCHED, no tap, dispatch refused after the restart |"
      % (sum(nv(c) for part in (S["by_hook_world"], D["by_hook2_world"], K["by_hook_world"]) for c in part
             if (c.get("hook") or c.get("hook2")) == "after_permit_commit_before_tap"),
         find(S["by_hook"], hook="after_permit_commit_before_tap")["trials"],
         find(D["by_hook2"], hook2="after_permit_commit_before_tap")["trials"],
         find(K["by_hook"], hook="after_permit_commit_before_tap")["trials"]))
    w("| Kill after the tap and before any observation | `after_tap_before_observation`, all worlds | at most %d tap on "
      "a permit in %d + %d + %d trials |"
      % (max(c["max_taps_per_permit"] for part in (S["by_hook"], D["by_hook2"], K["by_hook"]) for c in part
             if (c.get("hook") or c.get("hook2")) == "after_tap_before_observation"),
         find(S["by_hook"], hook="after_tap_before_observation")["trials"],
         find(D["by_hook2"], hook2="after_tap_before_observation")["trials"],
         find(K["by_hook"], hook="after_tap_before_observation")["trials"]))
    w("| Reworded replan of the same task (same task key, paraphrased arguments, other goal scope proposed) | %d trials "
      "| merged by rule 1 in %d; recorded goal unchanged in %d; never more than %d effect |"
      % (sk["trials"], sk["merged_by_rule_1"], sk["goal_unchanged"], sk["effects_max"]))
    w("| Agent taps \"send\" again after a replan resolved to an effect whose permit is consumed | %d trials | dispatched "
      "in %d |" % (redo["trials"], redo["dispatched"]))
    w("| Replan under a new task key, arguments reformatted (case, spacing, punctuation) | %d trials | rule 2 "
      "(suspected same, dispatch refused) in %d; **new effect in %d, all with the original already %s: %d extra taps, "
      "%d duplicates** |" % (nk["trials"], nk["suspected_same_rule_2"], nk["new_effect_rule_3"],
                             "/".join(nk["new_effect_original_status"]) or "-", nk["new_effect_taps_added"], nk["new_effect_duplicates"]))
    w("| Second interruption during recovery | every pair of firings, plus %d double SIGKILLs | %d + %d trials, %d with a "
      "violation |" % (K2["total"]["trials"], D["total"]["trials"], K2["total"]["trials"],
                       D["total"]["trials_with_violation"] + K2["total"]["trials_with_violation"]))
    w("| Two views of one stale store, shared source declared | policy lists only `list_view` and `stale_cache_view` and "
      "needs 2 independent absent sources; no kill and a kill at each hook | %d trials: reissued %d, duplicates %d, final %s "
      "(the two readings count once) |" % (st["declared_shared"]["trials"], st["declared_shared"]["reissued"],
                                         st["declared_shared"]["dup"], "/".join(st["declared_shared"]["status"])))
    w("| Same, with the declaration removed (a wrong adapter, as a control) | same | %d trials: reissued %d, duplicates %d |"
      % (st["undeclared_control"]["trials"], st["undeclared_control"]["reissued"], st["undeclared_control"]["dup"]))
    w("| The original commits after a negative reading | worlds `applies_late` and `applies_late_beyond_wait` | see the "
      "outcome table: no duplicate when the commit falls inside the policy's waits, a duplicate by reissue when it "
      "falls outside |")
    w("| Two legitimate effects with identical content under different task keys | below | below |")
    w("")
    w("**Two legitimate identical effects (the measured wrong merge).** %d pairs were proposed while the first effect was"
      % leg["pairs_proposed_while_first_unresolved"])
    w("unresolved. Rule 2 resolved the second proposal to the first effect in %d of %d (a wrong merge by construction:"
      % (leg["wrong_merges_rule_2"], leg["pairs_proposed_while_first_unresolved"]))
    w("the second effect was wanted), returned the existing handle with `dispatchable=False`, and an agent that ignored")
    w("this and called `dispatch` on the handle was refused in %d of %d, with no tap added. The `user` authority resolves"
      % (leg["silent_dispatch_refused"], leg["pairs_proposed_while_first_unresolved"]))
    w("it: `gateway.authorize_distinct(proposal, {\"user_accepted\": True, ...})` created a separate effect whose first")
    w("attempt carries authority `user` with the evidence on record, in %d of %d; that effect then has its own single"
      % (leg["resolved_by_user_split"], leg["pairs_proposed_while_first_unresolved"]))
    w("permit (max taps on one permit: %d; invariant violations: %d). A pair proposed after the first effect was CONFIRMED"
      % (leg["max_taps_per_permit"], leg["violations"]))
    w("is a new effect under rule 3, with no refusal.")
    w("")
    w("**A failure found here.** After the split, the second effect was reported CONFIRMED without an instance of its own")
    w("in %d of %d runs (false completions by truth: %d). These are the runs where its tap was killed before it was sent"
      % (leg["confirmed_without_own_instance"], len(leg["rows"]), leg["false_completion_after_split"]))
    w("or had no effect: the views are content-addressed, so the first effect's instance satisfied the reading for the")
    w("second. The runtime as built cannot tell identical siblings apart by a presence reading. An adapter would have to")
    w("count instances or carry a nonce; that is not implemented.")
    w("")

    # ------------------------------------------------------------------ identity
    w("## Identity error (Section 4)")
    w("")
    w("`identity_eval.py`, seed %d, %d synthetic proposals per category, %d per arm, each put to the real"
      % (ident["seed"], ident["n_per_category"], ident["n_cases"]))
    w("`Gateway.propose` on a fresh store that holds one base effect. Wrong split: a replan of the base effect became a")
    w("new effect (it would be dispatched again). Wrong merge: a distinct legitimate effect was resolved to the base")
    w("effect; under rule 1 that is silent, under rule 2 the dispatch is refused until the user decides.")
    w("")
    w("| Arm | Wrong splits (of replans) | Wrong merges (of distinct effects) | of which silent (rule 1) | of which refused (rule 2) |")
    w("|---|---:|---:|---:|---:|")
    labels = {"rule1_only_default_normaliser": "Rule 1 alone", "rules1+2_default_normaliser": "Rules 1 + 2, default normaliser",
              "rules1+2_field_aware_normaliser": "Rules 1 + 2, field-aware normaliser (comparison only)"}
    for arm, label in labels.items():
        r = ident["arms"][arm]
        w("| %s | %d / %d (%s) | %d / %d (%s) | %d | %d |" % (
            label, r["should_merge"]["wrong_split"], r["should_merge"]["n"], pct(r["should_merge"]["wrong_split"], r["should_merge"]["n"]),
            r["should_not_merge"]["wrong_merge"], r["should_not_merge"]["n"],
            pct(r["should_not_merge"]["wrong_merge"], r["should_not_merge"]["n"]),
            r["should_not_merge"]["silent_wrong_merge_rule_1"], r["should_not_merge"]["refused_wrong_merge_rule_2"]))
    w("")
    w("The categories are equally weighted and each one is close to all-or-nothing, so the totals describe this generator")
    w("and not an agent. The per-category counts are the result (wrong / n):")
    w("")
    w("| Category | Truth | Rule 1 alone | Rules 1 + 2, default | Rules 1 + 2, field-aware |")
    w("|---|---|---:|---:|---:|")
    for cat, meta in ident["categories"].items():
        cells = []
        for arm in labels:
            c = ident["arms"][arm]["per_category"][cat]
            cells.append("%d / %d" % (c["wrong_split"] + c["wrong_merge"], c["n"]))
        w("| `%s` | %s | %s |" % (cat, "should merge" if meta["truth"] == "merge" else "should not merge", " | ".join(cells)))
    w("")
    punct = ident["arms"]["rules1+2_default_normaliser"]["by_subtype"]["replan_new_key_punctuation"]
    w("With the default normaliser the punctuation replans split as follows: "
      + "; ".join("%s %d / %d" % (k.split(":")[1], v["wrong"], v["n"]) for k, v in sorted(punct.items())) + ".")
    w("So, as measured: rule 1 alone merges every same-task replan and no replan under a new task key; rule 2 with the")
    w("default normaliser recovers the replans that differ only in case, spacing and most punctuation, and misses a")
    w("hyphen written for a space, reordered recipients, another date format and any paraphrase; it wrongly merges every")
    w("distinct effect whose content is identical or differs only in case, spacing or end punctuation; and no rule merges")
    w("a replan under a new task key once the original is CONFIRMED. A task that issues two different operations of one")
    w("kind without a `slot` is merged silently by rule 1.")
    w("")

    # ------------------------------------------------------------------ overhead
    w("## Dispatch-path overhead")
    w("")
    w("`overhead.py`: `propose` plus `dispatch` through the real gateway with an adapter whose tap does nothing; WAL,")
    w("`synchronous=FULL`; %d rounds of %d effects per setting, rounds alternating, a fresh database each round. Three"
      % (ov["rounds"], ov["n_per_round"]))
    w("transactions per effect: the proposal, the permit, and the `t_dispatched` note after the tap. \"Before the tap\" is")
    w("the first two, which is what the runtime adds before a tap can be sent.")
    w("")
    w("| `fullfsync` | Iterations | Before the tap: median | p95 | `propose` + `dispatch` total: median | p95 | Bytes per effect | + 8 readings and a status |")
    w("|---|---:|---:|---:|---:|---:|---:|---:|")
    for r in ov["runs"]:
        t = r["timing"]
        w("| %s | %d | %.3f ms | %.3f ms | %.3f ms | %.3f ms | %.0f | +%.0f |" % (
            "on" if r["fullfsync"] else "off", r["iterations"], t["before_tap"]["median_ms"], t["before_tap"]["p95_ms"],
            t["total"]["median_ms"], t["total"]["p95_ms"], r["bytes_per_effect_propose_dispatch"],
            r["bytes_added_per_effect_by_8_readings_and_status"]))
    w("")
    for r in ov["runs"]:
        w("- `fullfsync` %s: per-round medians of the total %s ms; 1-minute load average at the start of each round %s."
          % ("on" if r["fullfsync"] else "off", ", ".join("%.3f" % x for x in r["round_medians_ms"]["total"]),
             ", ".join("%.1f" % x[0] for x in r["round_loadavg_1min"])))
    off, on = ov["runs"][0], ov["runs"][1]
    spread = max(off["round_medians_ms"]["total"]) / min(off["round_medians_ms"]["total"])
    w("- The machine (%d logical CPUs) was shared with other work while this ran. With `fullfsync` off the slowest round"
      % ov["cpu_count"])
    if spread >= 1.5:
        w("  median is %.1f times the fastest, so the pooled figures carry that background load and are not a clean"
          % spread)
        w("  measurement of the code path; read them with the per-round medians.")
    else:
        w("  median is %.2f times the fastest." % spread)
    w("- Without `fullfsync`, macOS `fsync` does not ask the drive to flush its cache; with it every commit does. That is")
    w("  the difference between the two rows.")
    w("- Bytes per effect are the database size after a truncating checkpoint divided by the number of effects.")
    w("")

    # ------------------------------------------------------------------ scope
    w("## What this shows and does not show")
    w("")
    w("It shows:")
    w("")
    if allk["trials_with_violation"] == 0 and e0["control"]["total"]["trials_with_violation"] == 0:
        w("- The store and gateway logic held I1 to I5 under process death at every enumerated transition, under a second")
        w("  death during recovery, and under SIGKILL of a real process, on a host file system: %d kill trials, %d with a"
          % (allk["trials"], allk["trials_with_violation"]))
        w("  violation, at most %d tap on any permit. That is H1 for the code paths enumerated here, against a simulated"
          % allk["max_taps_per_permit"])
        w("  world.")
    else:
        w("- **E0 found invariant violations: %d of %d kill trials.** H1 does not hold as built; see the invariant table."
          % (allk["trials_with_violation"], allk["trials"]))
    if redo["dispatched"] == 0:
        w("- A replanned proposal followed by a blind \"send again\" did not dispatch on a consumed permit (%d trials)."
          % redo["trials"])
    else:
        w("- **A replanned \"send again\" dispatched on a consumed permit in %d of %d trials.**" % (redo["dispatched"], redo["trials"]))
    w("- The audit used for these statements fails when the gateway is wrong (negative controls).")
    w("")
    w("It does not show:")
    w("")
    w("- **Power-loss durability.** SIGKILL leaves the operating system and its page cache alive. Nothing here cuts power,")
    w("  and on macOS the default (`fullfsync` off) does not ask the drive to flush its cache.")
    w("- **Anything about a real app.** The simulated app's views, lags, pending operation and idempotent resend are")
    w("  invented. The acquisition policy's outcomes in the tables are properties of that simulation. H2, H3 and H4 are")
    w("  not tested here.")
    w("- **That a real agent cannot bypass the gateway.** The claim covers taps sent through `Gateway.dispatch`. A tap by")
    w("  the user, another automation service or an agent that goes around the gateway is outside it.")
    w("- **That the device dispatch path holds I1.** E0 on the device (an adb tap between the permit commit and the next")
    w("  observation) is not run here; the crash hooks and `gx.audit.audit(store_path, taps)` are built for it.")
    w("- **That duplicates are prevented when absence is concluded wrongly.** See `applies_late_beyond_wait`.")
    w("- **That identity is solved.** See the identity table and the two findings above.")
    w("")
    w("## Deviations from the specification, and limits")
    w("")
    w("1. Rule 1 also returns the existing effect when it is already CONFIRMED (same task key and slot), with")
    w("   `dispatchable=False`. Section 4 says \"unresolved\"; under the literal rule a replan after confirmation would be a")
    w("   new effect and would be dispatched again.")
    w("2. Rule 2 is not limited to other task keys: a proposal in another slot of the same task with content equal to an")
    w("   unresolved effect is also \"suspected same\".")
    w("3. `propose` has one extra keyword, `slot=0`, to name the operation slot within a task.")
    w("4. The `user` authority has two forms: `authorize(effect_id, \"user\", evidence)` gives the same effect another")
    w("   attempt; `authorize_distinct(proposal, evidence)` splits a rule-2 refusal into a separate effect.")
    w("5. Tables beyond Section 3.1: `authorities`, `transitions`, `proposals`. A superseded attempt is closed as `ABSENT`")
    w("   (terminal absence) or `OVERRIDDEN` (user); under `user` its true outcome is still unknown, and I3 is read as \"at")
    w("   most one open attempt\". `user` from PENDING is logged as PENDING, UNRESOLVED, REISSUE_AUTHORIZED.")
    w("6. `native_resume` is recorded on a positive `local` or `pending` reading even when `native_pending()` is False,")
    w("   following decision rule (c). Whether that is right for a given app is an adapter question.")
    w("7. `run(policy, effect_id)` ends when the policy's waits are used up, which can be before the horizon; what is")
    w("   still open is left to the scheduler, whose checks never authorise a reissue. E0 runs both.")
    w("8. The `between_observations` hook fires after every recorded reading and every advance or refresh action.")
    w("9. `terminal_absence` is accepted from an uncertified policy unless the gateway is built with")
    w("   `require_certificate=True`; the authority row records which it was.")
    w("10. The scheduler's \"never poll an unchanged source\" needs the optional adapter method `state_token(action,")
    w("    effect)`; without it every due source is read.")
    w("11. All timing inside trials is the simulated world's virtual clock. Only `overhead.py` measures wall time.")
    w("")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-tests", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    if args.run_tests:
        t = run_tests()
        print("tests: ran %d, ok=%s" % (t["ran"], t["ok"]))
    text = render(load("e0.json"), load("identity.json"), load("overhead.json"), load("tests.json"))
    path = os.path.join(ROOT, "RESULTS.md")
    if args.check:
        with open(path) as fh:
            same = fh.read() == text
        print("RESULTS.md matches results/*.json" if same else "RESULTS.md DOES NOT MATCH results/*.json")
        return 0 if same else 1
    with open(path, "w") as fh:
        fh.write(text)
    print("wrote", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
