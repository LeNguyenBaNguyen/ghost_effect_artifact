#!/usr/bin/env python3
"""Write RESULTS.md and results/summary_v2.json from results/*.json, so neither can drift from the data.

    python3 make_results.py --run-tests    # run the unit tests, record them in results/tests.json, write both files
    python3 make_results.py                # write both files from the JSON that is there
    python3 make_results.py --check        # exit 1 if RESULTS.md or summary_v2.json differs from what the JSON gives

Inputs: e0.json (e0_crash_points.py), mutants.json (mutants_eval.py), powercut.json (powercut.py),
identity.json (identity_eval.py), overhead.json (overhead.py), tests.json (this script).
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
V1_RES = os.path.join(os.path.dirname(ROOT), "runtime", "results")
CHECKS = ("I1", "I2", "I3", "I4", "I5", "SM", "EX")


def load(name, base=RES):
    with open(os.path.join(base, name)) as fh:
        return json.load(fh)


def run_tests():
    t0 = time.time()
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"Ran (\d+) tests? in ([0-9.]+)s", proc.stderr)
    out = {"command": "python3 -m unittest discover -s tests -v", "ran": int(m.group(1)) if m else 0,
           "unittest_seconds": float(m.group(2)) if m else None, "wall_seconds": round(time.time() - t0, 2),
           "ok": proc.returncode == 0 and "\nOK" in proc.stderr, "returncode": proc.returncode,
           "tail": proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""}
    per_file = {}
    for name in sorted(os.listdir(os.path.join(ROOT, "tests"))):
        if name.startswith("test_") and name.endswith(".py"):
            with open(os.path.join(ROOT, "tests", name)) as fh:
                per_file[name] = len(re.findall(r"^    def test_", fh.read(), re.M))
    out["tests_per_file"] = per_file
    v1_tests = os.path.join(os.path.dirname(ROOT), "runtime", "tests")
    if os.path.isdir(v1_tests):
        same = []
        for name in sorted(os.listdir(v1_tests)):
            if name.endswith(".py"):
                with open(os.path.join(v1_tests, name), "rb") as a, open(os.path.join(ROOT, "tests", name), "rb") as b:
                    same.append(a.read() == b.read())
        out["v1_test_files"] = len(same)
        out["v1_test_files_unchanged"] = sum(same)
    with open(os.path.join(RES, "tests.json"), "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return out


def nv(cell):
    return sum(cell["violations"].values()) if cell else 0


def tr(cell):
    return cell["trials"] if cell else 0


def find(rows, **want):
    for r in rows:
        if all(r.get(k) == v for k, v in want.items()):
            return r
    return None


def pct(a, b):
    return "%.1f%%" % (100.0 * a / b) if b else "n/a"


def status_text(status):
    return ", ".join("%s %d" % kv for kv in sorted(status.items()))


def landed_kill_trials(e0):
    """Kill trials in which the kill landed: e0.json counts every dispatch-only random-kill trial,
    also the few whose child had finished before the kill came."""
    return e0["all_kill_trials"]["trials"] - (e0["untargeted"]["trials"] - e0["untargeted"]["killed"])


def anon(text):
    return re.sub(r"fx-[0-9a-f]+", "fx-...", text or "")


def trial_text(t):
    if not t:
        return "none"
    kill = "no kill" if not t.get("hook") else "kill at `%s` #%s" % (t["hook"], t.get("k", 1))
    if t.get("hook2"):
        kill += ", then at `%s` #%s" % (t["hook2"], t.get("k2", 1))
    extra = "".join(", %s `%s`" % (k, t[k]) for k in ("replan", "script") if t.get(k) not in (None, "none"))
    return "world `%s`, goal `%s`, %s%s" % (t["world"], t["goal"], kill, extra)


# --------------------------------------------------------------------------
# summary_v2.json: every number a paper would quote, flat
# --------------------------------------------------------------------------

def summary(e0, ident, ov, tests, mut, pc) -> dict:
    s = {}
    S, D, K, K2, LC, U, MX = e0["single"], e0["double"], e0["sigkill"], e0["sigkill_double"], e0["lifecycle"], e0["untargeted"], e0["mixed"]
    s["tests_run"], s["tests_ok"] = tests["ran"], bool(tests["ok"])
    s["tests_v1_files_unchanged"] = "%s/%s" % (tests.get("v1_test_files_unchanged"), tests.get("v1_test_files"))
    s["hooks_total"], s["hooks_new"] = len(e0["hooks"]), len(e0["hooks_new"])
    s["e0_all_kill_trials"] = landed_kill_trials(e0)
    s["e0_all_kill_trials_with_violation"] = e0["all_kill_trials"]["trials_with_violation"]
    s["e0_max_taps_per_permit"] = e0["all_kill_trials"]["max_taps_per_permit"]
    s["e0_control_trials"] = e0["control"]["total"]["trials"]
    s["e0_control_trials_with_violation"] = e0["control"]["total"]["trials_with_violation"]
    parts = (("single", S["total"]), ("double", D["total"]), ("sigkill", K["total"]), ("sigkill_double", K2["total"]),
             ("lifecycle_single", LC["single"]["total"]), ("lifecycle_double", LC["double"]["total"]),
             ("lifecycle_sigkill", LC["sigkill"]["total"]), ("lifecycle_sigkill_double", LC["sigkill_double"]["total"]))
    for name, total in parts:
        s["e0_%s_trials" % name] = total["trials"]
        s["e0_%s_trials_with_violation" % name] = total["trials_with_violation"]
    s["e0_lifecycle_double_pairs_available"] = LC["double"]["pairs_available"]
    s["e0_v1_subset_single_trials"] = S["v1_subset"]["trials"]
    s["e0_v1_subset_double_trials"] = D["v1_subset"]["trials"]
    for c in CHECKS:
        s["e0_violations_at_hooks_%s" % c] = e0["per_invariant"]["at_hooks"][c]
        s["e0_violations_random_time_%s" % c] = e0["per_invariant"]["random_time"][c]
    for h in e0["hooks"]:
        cols = (("single", find(S["by_hook"], hook=h)), ("double", find(D["by_hook2"], hook2=h)),
                ("sigkill", find(K["by_hook"], hook=h)), ("sigkill_double", find(K2["by_hook2"], hook2=h)),
                ("lifecycle_single", find(LC["single"]["by_hook"], hook=h)), ("lifecycle_double", find(LC["double"]["by_hook2"], hook2=h)),
                ("lifecycle_sigkill", find(LC["sigkill"]["by_hook"], hook=h)),
                ("lifecycle_sigkill_double", find(LC["sigkill_double"]["by_hook2"], hook2=h)))
        for name, cell in cols:
            s["hook_%s_%s_trials" % (h, name)] = tr(cell)
            s["hook_%s_%s_violations" % (h, name)] = nv(cell)
        s["hook_%s_trials" % h] = sum(tr(c) for _, c in cols)
        s["hook_%s_violations" % h] = sum(nv(c) for _, c in cols)
        s["hook_%s_is_new" % h] = h in e0["hooks_new"]
    for script, cell in LC["by_script"].items():
        s["lifecycle_%s_trials" % script] = cell["trials"]
        s["lifecycle_%s_trials_with_violation" % script] = cell["trials_with_violation"]
        for k in ("abandoned", "abandoned_still_in_pending", "dispatch_after_abandon", "repropose_after_abandon_dispatchable",
                  "abandoned_but_applied", "expired", "expired_open_at_end", "expired_confirmed_later",
                  "expired_open_not_in_pending", "expired_without_exactly_one_notice", "notices_never_delivered",
                  "notices_delivered_more_than_once", "reissue_after_deadline", "user_attempts", "dup_by_user_reissue",
                  "trials_where_a_door_opened"):
            if k in cell:
                s["lifecycle_%s_%s" % (script, k)] = cell[k]
    # mutants
    s["mutants"] = mut["totals"]["mutants"]
    s["mutants_grid_trials"] = mut["grid"]["trials"]
    s["mutants_control_trials_flagged"] = mut["control_unmutated"]["trials_flagged"]
    s["mutants_executed_trials"], s["mutants_flagged_trials"], s["mutants_missed_trials"] = (
        mut["totals"]["executed"], mut["totals"]["flagged"], mut["totals"]["missed"])
    s["mutants_with_a_miss"] = ", ".join(mut["totals"]["mutants_with_a_miss"]) or "none"
    s["mutants_never_executed"] = ", ".join(mut["totals"]["mutants_never_executed"]) or "none"
    for name, c in mut["mutants"].items():
        for k in ("trials", "executed", "flagged", "missed", "flagged_without_tap_times", "flagged_without_predecessor_check",
                  "aborted"):
            s["mutant_%s_%s" % (name, k)] = c[k]
    for name, c in mut["schema_kept"].items():
        s["mutant_%s_stopped_by_schema_when_kept" % name] = c["stopped_by_the_schema"]
    # power cut
    for mode, c in pc["modes"].items():
        for k in ("cycles", "cycles_audited", "errors", "sigkill_logged", "guest_ext4_recovery_seen",
                  "guest_previous_boot_orderly_shutdown", "store_unusable", "cycles_with_tap_without_committed_permit",
                  "taps_without_committed_permit", "cycles_with_lost_acknowledged_commit", "lost_acknowledged_commits",
                  "cycles_with_gx_audit_violation", "taps_total", "acknowledged_commits_total", "host_slept_cycles",
                  "docker_context_changed"):
            s["powercut_%s_%s" % (mode, k)] = c[k]
    s["powercut_FULL_gx_audit_false_alarm_cycles"] = pc["modes"]["FULL"]["cycles_with_gx_audit_violation"]
    s["powercut_FULL_gx_audit_false_alarms_contradicted_by_host_journal"] = pc["modes"]["FULL"]["gx_audit_abandon_order_contradicted_by_host_journal"]
    for mode, c in (pc.get("final") or {}).get("modes", {}).items():
        for k in ("cycles_audited", "store_unusable", "cycles_with_tap_without_committed_permit",
                  "cycles_with_lost_acknowledged_commit", "cycles_with_gx_audit_violation",
                  "cycles_where_the_store_clock_went_backwards", "largest_backward_step_s"):
            s["powercut_final_code_%s_%s" % (mode, k)] = c[k]
    # random-time kills
    s["random_kills_dispatch_only_trials"], s["random_kills_dispatch_only_killed"] = U["trials"], U["killed"]
    s["random_kills_dispatch_only_trials_with_violation"] = U["trials_with_violation"]
    s["random_kills_mixed_planned"], s["random_kills_mixed_landed"] = MX["kills_planned"], MX["kills_landed"]
    s["random_kills_mixed_chains"] = MX["chains"]
    s["random_kills_mixed_with_violation"] = MX["kills_with_violation"]
    s["random_kills_mixed_chains_with_violation"] = MX["chains_with_violation"]
    for phase, c in MX["by_phase"].items():
        s["random_kills_mixed_phase_%s" % phase] = c["kills"]
    s["random_kills_total_landed"] = U["killed"] + MX["kills_landed"]
    # identity
    short = {"rule1_only_default_normaliser": "rule1", "rules1+2_default_normaliser": "hold",
             "rules1+2_field_aware_normaliser": "field_aware", "rules1+2_default_normaliser_expired_release": "release"}
    for arm, a in ident["arms"].items():
        key = short[arm]
        s["identity_%s_wrong_splits" % key] = "%d/%d" % (a["should_merge"]["wrong_split"], a["should_merge"]["n"])
        s["identity_%s_wrong_merges" % key] = "%d/%d" % (a["should_not_merge"]["wrong_merge"], a["should_not_merge"]["n"])
        s["identity_%s_v1_wrong_splits" % key] = "%d/%d" % (a["v1_categories"]["should_merge"]["wrong_split"],
                                                            a["v1_categories"]["should_merge"]["n"])
        s["identity_%s_v1_wrong_merges" % key] = "%d/%d" % (a["v1_categories"]["should_not_merge"]["wrong_merge"],
                                                            a["v1_categories"]["should_not_merge"]["n"])
        for cat, c in a["per_category"].items():
            if cat not in ident["v1_categories"]:
                s["identity_%s_%s_wrong" % (key, cat)] = "%d/%d" % (c["wrong_split"] + c["wrong_merge"], c["n"])
    ex = ident["exits_from_expired_block"]
    for k in ("refused", "notice_queued_for_user", "still_refused_after_10_more_proposals_and_a_day",
              "exit_authorize_distinct_gives_dispatchable_effect", "exit_abandon_then_proposal_is_new"):
        s["identity_expired_block_%s" % k] = "%d/%d" % (ex[k], ex["cases"])
    for row in ov["runs"]:
        key = "overhead_fullfsync_%s" % ("on" if row["fullfsync"] else "off")
        s[key + "_before_tap_median_ms"] = round(row["timing"]["before_tap"]["median_ms"], 3)
        s[key + "_total_median_ms"] = round(row["timing"]["total"]["median_ms"], 3)
    return s


def check_claims(e0, ident, mut, pc, v1):
    """The prose of RESULTS.md states some readings of the tables in words.  Each is checked against
    the JSON here; a failed check stops the write, so a sentence cannot outlive the data it describes."""
    claims = {}
    full, off, norm = pc["modes"].get("FULL"), pc["modes"].get("OFF"), pc["modes"].get("NORMAL")
    claims["FULL: no acknowledged commit lost, no tap without permit, store always usable"] = bool(full) and (
        full["cycles_with_lost_acknowledged_commit"], full["cycles_with_tap_without_committed_permit"], full["store_unusable"]) == (0, 0, 0)
    claims["FULL: every gx.audit message is the abandon-order one and the host journal contradicts it"] = bool(full) and (
        full["gx_audit_messages_total"] == full["gx_audit_abandon_order_messages"]
        == full["gx_audit_abandon_order_contradicted_by_host_journal"])
    fin = (pc.get("final") or {}).get("modes", {}).get("FULL")
    claims["confirmation campaign with the final code: FULL clean, audit included"] = fin is None or (
        fin["cycles_with_lost_acknowledged_commit"], fin["cycles_with_tap_without_committed_permit"], fin["store_unusable"],
        fin["cycles_with_gx_audit_violation"], fin["errors"]) == (0, 0, 0, 0, 0)
    claims["FULL and OFF: at least 40 audited cuts each"] = bool(full and off) and min(full["cycles_audited"], off["cycles_audited"]) >= 40
    claims["OFF control sees loss"] = bool(off) and off["cycles_with_lost_acknowledged_commit"] + off["store_unusable"] > 0
    claims["NORMAL loses acknowledged commits"] = norm is None or norm["cycles_with_lost_acknowledged_commit"] > 0
    claims["every cut was a logged SIGKILL with the workload running"] = all(
        c["sigkill_logged"] == c["cycles_audited"] == c["cut_landed_while_workload_alive"] for c in pc["modes"].values())
    claims["no guest boot before a cut ended in an orderly shutdown"] = all(
        c["guest_previous_boot_orderly_shutdown"] == 0 for c in pc["modes"].values())
    claims["unmutated runtime not flagged on the mutant grid"] = (mut["control_unmutated"]["trials_flagged"],
                                                                  mut["control_unmutated"]["aborted"]) == (0, 0)
    claims["at least two mutants per invariant, all executed"] = all(
        mut["by_group"].get(i, {"mutants": 0})["mutants"] >= 2 for i in ("I1", "I2", "I3", "I4", "I5")) and not mut["totals"]["mutants_never_executed"]
    redo = mut["mutants"].get("I1_tap_on_consumed_permit")
    claims["redo misses are all kills between permit commit and tap"] = redo is None or set(redo["missed_by_kill"]) <= {
        "kill at after_permit_commit_before_tap"}
    drops = mut["mutants"].get("I5_pending_drops_expired")
    claims["pending-drops-expired misses all follow a kill and end in a final state"] = drops is None or not drops["missed"] or (
        "no kill" not in drops["missed_by_kill"] and set(drops["missed_final_status"]) <= {"CONFIRMED", "ABANDONED"})
    claims["misses are explained: only the two mutants discussed have any"] = set(mut["totals"]["mutants_with_a_miss"]) <= {
        "I1_tap_on_consumed_permit", "I5_pending_drops_expired"}
    i3 = mut["mutants"].get("I3_second_open_attempt")
    claims["the predecessor check closed a miss"] = i3 is None or i3["flagged_without_predecessor_check"] < i3["flagged"] == i3["executed"]
    hold = ident["arms"]["rules1+2_default_normaliser"]["per_category"]
    claims["hold: wrong merges after expiry are refused, not silent"] = hold["distinct_new_key_identical_after_expired"]["same_effect"] == 0
    claims["never-sent expired and abandoned effects do not block"] = (
        hold["new_key_identical_after_expired_unsent"]["wrong_merge"], hold["distinct_new_key_identical_after_abandoned"]["wrong_merge"]) == (0, 0)
    if v1.get("identity"):
        claims["the sixteen v1 identity categories give the v1 counts"] = all(
            ident["arms"][arm]["per_category"][cat] == cell for arm, a in v1["identity"]["arms"].items()
            for cat, cell in a["per_category"].items())
    if v1.get("e0"):
        claims["the v1 trials are a subset"] = (e0["single"]["v1_subset"]["trials"], e0["double"]["v1_subset"]["trials"]) == (
            v1["e0"]["single"]["total"]["trials"], v1["e0"]["double"]["total"]["trials"])
    claims["no false completion in trials killed at a hook"] = sum(
        c["false_completion"] for c in e0["single"]["by_hook_world"] + e0["double"]["by_hook2_world"] + e0["sigkill"]["by_hook_world"]) == 0
    claims["at least 1000 random-time kills landed"] = e0["untargeted"]["killed"] + e0["mixed"]["kills_landed"] >= 1000
    failed = [name for name, ok in claims.items() if not ok]
    if failed:
        raise SystemExit("RESULTS.md prose is not supported by the JSON: " + "; ".join(failed))


# --------------------------------------------------------------------------
# RESULTS.md
# --------------------------------------------------------------------------

def render(e0, ident, ov, tests, mut, pc, v1) -> str:
    check_claims(e0, ident, mut, pc, v1)
    L = []
    w = L.append
    hooks, worlds = e0["hooks"], e0["worlds"]
    S, D, K, K2, LC, U, MX = e0["single"], e0["double"], e0["sigkill"], e0["sigkill_double"], e0["lifecycle"], e0["untargeted"], e0["mixed"]
    allk = e0["all_kill_trials"]
    new = set(e0["hooks_new"])

    w("# GhostEffect reframe: runtime v2 (`gx`), what was added to the E0 evidence")
    w("")
    w("Everything below except the power-cut section is measured on the simulated app in `gx/simapp.py`, which is a **test")
    w("double**, on the host file system of one machine (%s, Python %s, SQLite %s). No device, emulator or network was used."
      % (e0["environment"]["platform"], e0["environment"]["python"], e0["environment"]["sqlite"]))
    w("This file and `results/summary_v2.json` are written by `make_results.py` from `results/*.json`; do not edit them by hand.")
    w("`runtime/` (the package the device campaigns use) is unchanged; this folder is a copy with the additions below.")
    w("")
    w("## How to run")
    w("")
    w("```sh")
    w("cd experiments/reframe-20261125-claude/runtime-v2")
    w("python3 -m unittest discover -s tests -v     # unit tests, about 20 s")
    w("python3 e0_crash_points.py --lifecycle-double %d --chains %d   # E0 v2 -> results/e0.json, results/e0_trials.jsonl.gz (2 cores)"
      % (e0["lifecycle"]["double"]["total"]["trials"], e0["mixed"]["chains"]))
    w("python3 mutants_eval.py                      # audit sensitivity -> results/mutants.json (2 cores)%s"
      % ("; run here in %d parts with --only and joined with --merge" % mut["run_in_parts"] if mut.get("run_in_parts") else ""))
    w("python3 powercut.py                          # guest power cuts -> results/powercut.json")
    w("python3 powercut.py --tag final --modes FULL:12,OFF:4 --seed 20261126   # the same with the final code -> results/powercut_final.json")
    w("#   both need: colima start gx-power --cpu 1 --memory 2 --disk 10 --activate=false   (deleted again after the runs)")
    w("python3 identity_eval.py                     # identity errors -> results/identity.json")
    w("python3 overhead.py                          # dispatch-path overhead -> results/overhead.json")
    w("python3 make_results.py --run-tests          # reruns the tests, writes results/tests.json, this file, results/summary_v2.json")
    w("python3 make_results.py --check              # fails if either file does not match the JSON")
    w("```")
    w("")
    w("Unit tests at the time of writing: **%d run, %s** (`%s`, %.1f s by unittest's own clock). The %s test files of"
      % (tests["ran"], "all passing" if tests["ok"] else "FAILING: " + tests["tail"], tests["command"],
         tests["unittest_seconds"] or 0.0, tests.get("v1_test_files", "?")))
    w("`runtime/tests` are here byte for byte (%s of %s identical) and pass against the extended package; %d tests in"
      % (tests.get("v1_test_files_unchanged", "?"), tests.get("v1_test_files", "?"),
         sum(n for f, n in tests["tests_per_file"].items() if f in ("test_lifecycle.py", "test_hooks_v2.py", "test_audit_v2.py"))))
    w("`test_lifecycle.py`, `test_hooks_v2.py` and `test_audit_v2.py` are new.")
    w("")

    # ------------------------------------------------------------------ overview
    v1e = v1.get("e0") if v1 else None
    w("## What was added, section by section")
    w("")
    w("| Reviewer point | `runtime/RESULTS.md` | Here |")
    w("|---|---|---|")
    w("| Kills inside the interpreter | %s crash hooks, all at the gateway | %d hooks: the same %d and %d new ones in the "
      "interpreter, the authority transaction, the scheduler and the expiry path (Section 1) |"
      % (len(v1e["hooks"]) if v1e else "6", len(hooks), len(e0["hooks_v1"]), len(new)))
    w("| Kill trials | %s | %d (Section 1) |" % (v1e["all_kill_trials"]["trials"] if v1e else "4004", landed_kill_trials(e0)))
    w("| Wrong runtimes | 2 wrong gateways, both for I1, no criterion for \"exercised\" | %d mutants, at least 2 per "
      "invariant, each with its mutated path instrumented (Section 2) |" % mut["totals"]["mutants"])
    w("| Power loss | not tested | %d abrupt cuts of a guest VM, %s (Section 3) |"
      % (sum(c["cycles_audited"] for c in pc["modes"].values()),
         ", ".join("%d with `synchronous=%s`" % (c["cycles_audited"], m) for m, c in pc["modes"].items())))
    w("| Lifecycle | `CONFIRMED` the only final state; no abandon, no expiry | `ABANDONED`, per-effect deadline and expiry "
      "notices, the identity rule for both, invariants restated in `API.md` (Section 4) |")
    w("| Random-time kills | %s, dispatch-only workload | %d: %d of the same kind and %d in a workload that also recovers, "
      "schedules and takes user decisions (Section 5) |"
      % (v1e["untargeted"]["killed"] if v1e else "60", U["killed"] + MX["kills_landed"], U["killed"], MX["kills_landed"]))
    w("")
    w("**Headline.** %d kill trials, %d with an invariant violation, at most %d tap on any permit. The audit that says so "
      "flagged %d of the %d mutant trials in which a mutated path executed (%s); the %d it missed are listed in Section 2."
      % (landed_kill_trials(e0), allk["trials_with_violation"], allk["max_taps_per_permit"], mut["totals"]["flagged"],
         mut["totals"]["executed"], pct(mut["totals"]["flagged"], mut["totals"]["executed"]), mut["totals"]["missed"]))
    full = pc["modes"].get("FULL")
    if full:
        w("With `synchronous=FULL`, %d of %d guest power cuts lost an acknowledged commit and %d left a tap in the host "
          "journal without its committed permit." % (full["cycles_with_lost_acknowledged_commit"], full["cycles_audited"],
                                                     full["cycles_with_tap_without_committed_permit"]))
    w("")

    # ------------------------------------------------------------------ 1. hooks
    w("## 1. Kills inside the interpreter, the authority transaction and the scheduler")
    w("")
    w("One trial is as in `runtime/RESULTS.md`: a controller proposes one effect, dispatches it and runs the frozen policy")
    w("(`%s`, rule `%s`, waits: %s; then the scheduler, %s, up to the %g s horizon). It is killed at one firing of one hook,"
      % (e0["policy"]["name"], e0["policy"]["rule"], "; ".join(e0["policy"]["waits"]), e0["policy"]["scheduler_to_horizon"],
         e0["policy"]["horizon_s"]))
    w("the store is reopened by a fresh gateway, the agent optionally replans and taps \"send\" again, recovery runs to the")
    w("horizon, and `gx/audit.py` runs after every restart. A hook that fires several times is killed at **every** firing.")
    w("")
    w("New hooks and the windows the reviewers named:")
    w("")
    w("| Hook | Where it fires | Window |")
    w("|---|---|---|")
    windows = {
        "after_reading_before_authority": ("interpreter", "the readings are recorded; `native_resume` or `terminal_absence` is about to be requested"),
        "after_authority_grant_before_new_attempt": ("store, inside the authority transaction", "the authority row is written; the new attempt and its permit are not"),
        "after_reissue_permit_before_dispatch": ("interpreter", "the reissue permit is committed; `dispatch` has not been called (also on a restart that finds `REISSUE_AUTHORIZED`)"),
        "after_advance_action_before_record": ("gateway", "the adapter ran an `advance` or `refresh` action; its row is not written"),
        "after_advance_before_reading": ("interpreter", "an `advance` or `refresh` action returned; the next reading has not started"),
        "after_wakeup_before_check": ("scheduler", "woken for an effect, not yet checked"),
        "after_check_before_reschedule": ("scheduler", "checked; the obligation is not yet rescheduled"),
        "after_expiry_commit_before_notify": ("gateway", "expiry flag and notice committed; the user callback has not run"),
    }
    for h in e0["hooks_new"]:
        w("| `%s` | %s | %s |" % (h, windows[h][0], windows[h][1]))
    w("")
    w("Worlds (%d): the five of `runtime/` (%s) and `not_applied_twice`, in which the reissued attempt has no effect"
      % (len(worlds), ", ".join("`%s`" % x for x in e0["worlds_v1"])))
    w("either, so that the effect stays open and the scheduler has work. Goal scopes: %s."
      % ", ".join("`%s`" % g for g in e0["goals"]))
    w("")
    w("### Result")
    w("")
    w("| Part | Kill | Trials | Kills that landed | Trials with a violation | Max taps on one permit |")
    w("|---|---|---:|---:|---:|---:|")
    row = lambda label, kill, t, landed=None: w("| %s | %s | %d | %d | %d | %d |" % (
        label, kill, t["trials"], t["kills_reached"] if landed is None else landed, t["trials_with_violation"], t["max_taps_per_permit"]))
    row("One interruption, every firing x every replan", "exception at the hook, store reopened", S["total"])
    row("Second interruption during recovery, every pair of firings", "exception, twice", D["total"])
    row("One interruption, %d SIGKILLs in every (hook, world) cell the hook fires in" % K["per_cell"], "SIGKILL of a child process at the hook", K["total"])
    row("Two interruptions", "SIGKILL of the main child and of the recovery child", K2["total"], K2["killed_twice"])
    row("Lifecycle scripts (Section 4), one interruption, every firing", "exception", LC["single"]["total"])
    row("Lifecycle scripts, second interruption, seeded sample of %d pairs" % LC["double"]["pairs_available"], "exception, twice", LC["double"]["total"])
    row("Lifecycle scripts, one interruption", "SIGKILL of a child process at the hook", LC["sigkill"]["total"])
    row("Lifecycle scripts, two interruptions", "SIGKILL twice", LC["sigkill_double"]["total"], LC["sigkill_double"]["killed_twice"])
    w("| Random-time kill, dispatch-only workload (as in `runtime/`) | SIGKILL after a random delay | %d | %d | %d | %d |"
      % (U["trials"], U["killed"], U["trials_with_violation"], U["max_taps_per_permit"]))
    w("| Random-time kill, mixed workload (Section 5) | SIGKILL after a random delay | %d | %d | %d | %d |"
      % (MX["kills_planned"], MX["kills_landed"], MX["kills_with_violation"], MX["max_taps_per_permit"]))
    w("| **All kill trials** (kills that landed) | | | **%d** | **%d** | **%d** |"
      % (landed_kill_trials(e0), allk["trials_with_violation"], allk["max_taps_per_permit"]))
    w("")
    w("Controls without a kill: %d trials, %d with a violation. The trials of `runtime/` are a subset: restricted to its six"
      % (e0["control"]["total"]["trials"], e0["control"]["total"]["trials_with_violation"]))
    w("hooks and five worlds, this run has %d one-kill and %d second-kill trials (`runtime/RESULTS.md`: %s and %s)."
      % (S["v1_subset"]["trials"], D["v1_subset"]["trials"], v1e["single"]["total"]["trials"] if v1e else "585",
         v1e["double"]["total"]["trials"] if v1e else "3059"))
    w("")
    w("### Trials and violations per hook")
    w("")
    w("`viol` is the number of violation messages (I1 to I5, SM, EX) summed over the trials of the cell. \"Second kill\"")
    w("counts trials by the hook of the second kill; the first kill of those trials ranges over all firings.")
    w("")
    w("| Hook | New | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol | SIGKILL twice: trials | viol | "
      "Lifecycle, one kill: trials | viol | Lifecycle, second kill: trials | viol | Lifecycle, SIGKILL: trials | viol | "
      "Lifecycle, SIGKILL twice: trials | viol |")
    w("|---|---|" + "---:|" * 16)
    tot = [0] * 16
    for h in hooks:
        cells = (find(S["by_hook"], hook=h), find(D["by_hook2"], hook2=h), find(K["by_hook"], hook=h), find(K2["by_hook2"], hook2=h),
                 find(LC["single"]["by_hook"], hook=h), find(LC["double"]["by_hook2"], hook2=h), find(LC["sigkill"]["by_hook"], hook=h),
                 find(LC["sigkill_double"]["by_hook2"], hook2=h))
        vals = [x for c in cells for x in (tr(c), nv(c))]
        tot = [p + q for p, q in zip(tot, vals)]
        w("| `%s` | %s | %s |" % (h, "yes" if h in new else "", " | ".join(str(x) for x in vals)))
    w("| **total** | | %s |" % " | ".join("**%d**" % x for x in tot))
    w("")
    w("Per invariant, all trials killed at a hook: " + ", ".join("%s %d" % (c, e0["per_invariant"]["at_hooks"][c]) for c in CHECKS)
      + "; random-time kills: " + ", ".join("%s %d" % (c, e0["per_invariant"]["random_time"][c]) for c in CHECKS) + ".")
    w("")
    w("### Per hook and world (script `none`)")
    w("")
    w("A dash means the hook does not fire in that world.")
    w("")
    w("| Hook | World | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol |")
    w("|---|---|---:|---:|---:|---:|---:|---:|")
    for h in hooks:
        for x in worlds:
            a, b, c = find(S["by_hook_world"], hook=h, world=x), find(D["by_hook2_world"], hook2=h, world=x), \
                find(K["by_hook_world"], hook=h, world=x)
            if not (a or b or c):
                w("| `%s` | `%s` | - | - | - | - | - | - |" % (h, x))
                continue
            w("| `%s` | `%s` | %d | %d | %d | %d | %d | %d |" % (h, x, tr(a), nv(a), tr(b), nv(b), tr(c), nv(c)))
    w("")
    modes = {r["kill_mode"]: r for r in K["by_kill_mode"]}
    ab = {r["audit_before_recovery"]: r["trials"] for r in K["by_audit_before_recovery"]}
    w("SIGKILL details: %d cells; the hook writes a marker and then sends itself SIGKILL (%d trials) or blocks until the"
      % (K["cells"], modes.get("self", {}).get("trials", 0)))
    w("parent kills it (%d trials); %d of %d children died of signal 9; the recovering process exited normally in %d of %d;"
      % (modes.get("block", {}).get("trials", 0), K["total"]["kills_reached"], K["total"]["trials"],
         K["total"]["trials"] - K["recover_failed"], K["total"]["trials"]))
    w("the auditing parent opened the store between kill and recovery in %d trials. With a lifecycle script: %d of %d died"
      % (ab.get(True, 0), LC["sigkill"]["total"]["kills_reached"], LC["sigkill"]["total"]["trials"]))
    w("of signal 9, recovery failed in %d." % LC["sigkill"]["recover_failed"])
    w("")
    fails = [(name, part.get("smallest_failing")) for name, part in (
        ("one kill", S), ("second kill", D), ("SIGKILL", K), ("SIGKILL twice", K2), ("lifecycle, one kill", LC["single"]),
        ("lifecycle, second kill", LC["double"]), ("lifecycle, SIGKILL", LC["sigkill"]),
        ("lifecycle, SIGKILL twice", LC["sigkill_double"])) if part.get("smallest_failing")]
    if fails:
        w("**Violations found.** Smallest reproducing trial per part:")
        w("")
        for name, t in fails:
            w("- %s: %s: %s" % (name, trial_text(t), "; ".join(anon(m) for m in (t.get("violation_messages") or [])[:2])))
    else:
        w("No trial killed at a hook has a violation, so there is no reproducing case to give.")
    w("")

    # outcomes
    w("### Outcomes against the simulated world's truth (losses, not invariants)")
    w("")
    w("One-kill, second-kill and SIGKILL-at-hook trials with script `none`. `dup`: more instances than intended. `dup by")
    w("reissue`: the effect also carries a `terminal_absence` attempt. `false completion`: CONFIRMED with no instance.")
    w("")
    w("| World | Kill trials | Final status | dup | dup by reissue | false completion |")
    w("|---|---:|---|---:|---:|---:|")
    late = "applies_late_beyond_wait"
    for x in worlds:
        cells = [c for c in [find(S["by_world"], world=x)] + [r for r in D["by_hook2_world"] if r["world"] == x]
                 + [r for r in K["by_hook_world"] if r["world"] == x] if c]
        status = {}
        for c in cells:
            for k, v in c["status"].items():
                status[k] = status.get(k, 0) + v
        w("| `%s` | %d | %s | %d | %d | %d |" % (x, sum(c["trials"] for c in cells), status_text(status), sum(c["dup"] for c in cells),
                                               sum(c["dup_by_controller_reissue"] for c in cells), sum(c["false_completion"] for c in cells)))
    w("")
    held, rp = e0["not_confirmed_at_horizon"], e0["replan"]
    hook_cells = S["by_hook_world"] + D["by_hook2_world"] + K["by_hook_world"]
    w("- Duplicates by controller reissue outside `%s`: %d. In that world the original commits after the policy has read"
      % (late, sum(c["dup_by_controller_reissue"] for c in hook_cells if c["world"] != late)))
    w("  every listed view as absent for its whole wait; the reissue has its authority and readings on record, no invariant")
    w("  is violated, and this is the loss that whole-policy certification must bound. Unchanged from `runtime/`.")
    w("- False completions in these trials: %d." % sum(c["false_completion"] for c in hook_cells))
    w("- %d trials ended not CONFIRMED (%s), still open and in `pending()`: %d in `not_applied_twice` (by construction), %d with a"
      % (held["trials"], ", ".join(held["status"]), held["in_reissue_fails_too_world"], held["with_a_kill_between_permit_commit_and_tap"]))
    w("  kill between a permit commit and its tap; in %d the single controller reissue was already used." % held["reissue_already_used"])
    nk, sk, redo = rp["new_key_reformatted"], rp["same_key_reworded"], rp["redo_on_consumed_permit"]
    w("- Replans: a reworded replan under the same task key merged by rule 1 in %d of %d trials (recorded goal unchanged in"
      % (sk["merged_by_rule_1"], sk["trials"]))
    w("  %d); a blind \"send again\" on a consumed permit dispatched in %d of %d; a reformatted replan under a new key was"
      % (sk["goal_unchanged"], redo["dispatched"], redo["trials"]))
    w("  refused by rule 2 in %d of %d and became a new effect in %d (original already %s; %d duplicates), as in `runtime/`."
      % (nk["suspected_same_rule_2"], nk["trials"], nk["new_effect_rule_3"], "/".join(nk["new_effect_original_status"]) or "-",
         nk["new_effect_duplicates"]))
    st, leg = e0["stale_two_views"], e0["identical_legit"]
    w("- Named cases rerun unchanged: two views of one stale store with the shared source declared, %d trials, reissued %d,"
      % (st["declared_shared"]["trials"], st["declared_shared"]["reissued"]))
    w("  duplicates %d (undeclared control: reissued %d of %d, duplicates %d); two legitimate identical effects, %d pairs,"
      % (st["declared_shared"]["dup"], st["undeclared_control"]["reissued"], st["undeclared_control"]["trials"],
         st["undeclared_control"]["dup"], leg["pairs_proposed_while_first_unresolved"]))
    w("  refused by rule 2 in %d, split by the user in %d, **CONFIRMED without an instance of its own in %d runs** (the"
      % (leg["wrong_merges_rule_2"], leg["resolved_by_user_split"], leg["confirmed_without_own_instance"]))
    w("  content-addressed views cannot tell identical siblings apart; this failure of `runtime/RESULTS.md` is not fixed here).")
    w("")

    # ------------------------------------------------------------------ 2. mutants
    G, ctrl = mut["grid"], mut["control_unmutated"]
    w("## 2. Mutants: can the audit fail, and when does a trial count")
    w("")
    w("`mutants.py` holds %d deliberately wrong copies of the package. A mutant is a list of textual replacements in the"
      % mut["totals"]["mutants"])
    w("real source (each must apply exactly once), so it is the real code with one fault. **Sensitivity criterion: a")
    w("trial exercises a mutant if and only if the mutated code path executed in it.** Every mutant counts executions of")
    w("its mutated path (`mutlog.hit`; for a fault inside a store transaction, after that transaction committed; for a")
    w("fault in `pending()`, the audit's own `pending()` call on the reopened store counts, since that call is what I5 is")
    w("about). The figure to read is flagged / executed.")
    w("")
    w("Grid, the same for every mutant and for the unmutated runtime: %d trials (%d worlds x %d goals; script `none` with"
      % (G["trials"], len(G["worlds"]), len(G["goals"])))
    w("the three replans, and the %d lifecycle scripts; each without a kill (%d trials) and with a kill at the first firing"
      % (len(G["scripts"]) - 1, G["without_a_kill"]))
    w("of every hook that fires in the unmutated run). Unmutated runtime on this grid: %d trials flagged, %d aborted."
      % (ctrl["trials_flagged"], ctrl["aborted"]))
    w("")
    w("| Mutant | Inv. | What it does wrong | Trials | Executed | Flagged | Flagged / executed | Missed | Flagged without tap times | Aborted |")
    w("|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for name, c in mut["mutants"].items():
        w("| `%s` | %s | %s | %d | %d | %d | %s | %d | %d | %d |" % (
            name, c["invariant"], c["about"], c["trials"], c["executed"], c["flagged"], pct(c["flagged"], c["executed"]),
            c["missed"], c["flagged_without_tap_times"], c["aborted"]))
    t = mut["totals"]
    w("| **all %d** | | | | **%d** | **%d** | **%s** | **%d** | | |"
      % (t["mutants"], t["executed"], t["flagged"], pct(t["flagged"], t["executed"]), t["missed"]))
    w("")
    w("- \"Executed\" and \"flagged\" count trials. \"Aborted\": the mutated runtime raised an exception to the harness and")
    w("  the trial has no final audit; these trials are in neither column (%d in all, %d of them after the mutated path ran)."
      % (sum(c["aborted"] for c in mut["mutants"].values()), sum(c["aborted_after_executing"] for c in mut["mutants"].values())))
    w("- A trial flagged without the mutated path having executed: %d over all mutants."
      % sum(c["flagged_but_not_executed"] for c in mut["mutants"].values()))
    w("- Mutants whose mutated path never executed on the grid: %s." % (", ".join("`%s`" % n for n in t["mutants_never_executed"]) or "none"))
    w("- Flagged by the check of the invariant the mutant was written against: "
      + ", ".join("`%s` %d/%d" % (n, c["flagged_by_own_check"], c["flagged"]) for n, c in mut["mutants"].items()
                  if c["flagged_by_own_check"] != c["flagged"]) + "; all others in every flagged trial."
      if any(c["flagged_by_own_check"] != c["flagged"] for c in mut["mutants"].values())
      else "- Every flagged trial was flagged by the check of the invariant the mutant was written against.")
    w("")
    w("### Audit misses (findings)")
    w("")
    missers = [(n, c) for n, c in mut["mutants"].items() if c["missed"]]
    if not missers:
        w("None: every trial in which a mutated path executed was flagged.")
    tb, redo_m = mut["mutants"].get("I1_tap_before_commit"), mut["mutants"].get("I1_tap_on_consumed_permit")
    for n, c in missers:
        w("- **`%s`: %d of %d executed trials not flagged** (%s). Smallest reproducing trial: %s."
          % (n, c["missed"], c["executed"], ", ".join("%s: %d" % kv for kv in c["missed_by_kill"].items()),
             trial_text(c["smallest_missed_trial"])))
        if n == "I5_pending_drops_expired" and "missed_final_status" in c:
            w("  Reading: a healed transient. In all %d a kill left the effect open and not yet past its deadline (status"
              % c["missed"])
            w("  right after the kill: %s). After the restart the runtime's own `pending()` flagged it expired and, being"
              % ", ".join("%s %d" % kv for kv in c["missed_status_right_after_the_kill"].items()))
            w("  mutated, left it out, so recovery never ran the policy for it. The scheduler, which serves obligations and")
            w("  does not call `pending()`, resolved it later (final status: %s). At each audit no expired effect was open:"
              % ", ".join("%s %d" % kv for kv in c["missed_final_status"].items()))
            w("  before the restart the flag was not set, at the end the effect was final. An open effect was dropped once")
            w("  and the audit, which checks the state at the moments it runs, has no trace of it.")
        if n != "I1_tap_on_consumed_permit":
            continue
        w("  Reading: in the missed trials the kill fell after the permit commit and before the tap, so the permit's own")
        w("  tap was never sent, and the mutant's redo is the only tap on that consumed permit. One tap on one consumed")
        w("  permit is a state the correct gateway also produces; the store and the tap log cannot tell them apart, and")
        w("  I1 as stated (at most one tap per permit, after its commit) is not violated in the world. The fault is only")
        w("  visible when the first tap also happened (%d trials, all flagged). `tests/test_audit_v2.py` pins this case." % redo_m["flagged"])
    if tb:
        w("- **Ordering faults need tap times or a kill in the window.** `I1_tap_before_commit` is flagged in %d of %d"
          % (tb["flagged"], tb["executed"]))
        w("  executed trials when the audit has tap times on the store's clock, and in %d of %d (%s) without them: only where"
          % (tb["flagged_without_tap_times"], tb["executed"], pct(tb["flagged_without_tap_times"], tb["executed"])))
        w("  a kill left a tap whose permit is unconsumed. A device rig whose tap log is not on the host's clock is in the")
        w("  second position.%s" % (
            " The %d of %d in `runtime/RESULTS.md` mixes this with trials in which the wrong path did not run at all."
            % (sum(n["trials_with_violation"] for n in v1["e0"]["negative_controls"].values()),
               sum(n["trials"] for n in v1["e0"]["negative_controls"].values())) if v1.get("e0") else ""))
    i3 = mut["mutants"].get("I3_second_open_attempt")
    if i3:
        w("- **One miss was closed by a new check.** `I3_second_open_attempt` was flagged in %d of %d executed trials by the"
          % (i3["flagged_without_predecessor_check"], i3["executed"]))
        w("  audit as first extended (smallest case: world `not_applied_twice`, goal `local`, no kill, script")
        w("  `abandon_after_policy`): where the user abandoned the effect afterwards, the abandon closed the stray open")
        w("  attempt and the end state looked legal. The audit now also requires an attempt that has a successor to be")
        w("  closed as its successor's authority says (`ABSENT` or `OVERRIDDEN`); with it %d of %d are flagged. The first"
          % (i3["flagged"], i3["executed"]))
        w("  figure is produced by `audit(..., predecessor_check=False)`.")
    w("")
    if mut["schema_kept"]:
        w("### The same faults with the schema constraint left in place")
        w("")
        w("Four mutants also remove a unique index or trigger that would otherwise stop them. Run with the constraint kept:")
        w("")
        w("| Mutant | Constraint | Trials | Stopped by the schema (IntegrityError) | Committed the fault | Other aborts |")
        w("|---|---|---:|---:|---:|---:|")
        for n, c in mut["schema_kept"].items():
            w("| `%s` | %s | %d | %d | %d | %d |" % (n, c["constraint"], c["trials"], c["stopped_by_the_schema"], c["executed"], c["other_aborts"]))
        w("")
        part = [(n, c) for n, c in mut["schema_kept"].items() if c["executed"]]
        if part:
            w("Where \"committed the fault\" is not zero the constraint stops only part of the fault: "
              + "; ".join("`%s`, %d trials, %d of them flagged" % (n, c["executed"], c["executed_and_flagged"]) for n, c in part)
              + " (the trigger stops the dispatch after the abandon, not the abandon that leaves the permit usable).")
            w("")
    w("Audit checks added in this version (marked `v2` in `gx/audit.py`): tap time against permit commit time and against")
    w("an abandon (when the clocks are shared); revoked permits; authority rows without their attempt; `terminal_absence`")
    w("with a positive reading on record; the predecessor check above; `ABANDONED` backed by a user authority; rows that")
    w("belong to no effect; effect ids the harness was handed; `integrity_check`; and the expiry checks (EX).")
    w("")

    # ------------------------------------------------------------------ 3. power cut
    w("## 3. Guest power cut of the store")
    w("")
    vm = pc["vm"]
    w("A dedicated VM (Colima profile `%s`, Lima instance `%s`, %s, %d vCPU, %d GiB; guest: %s) runs `powercut_guest.py`"
      % (vm["profile"], vm["instance"], vm["vm_type"], vm["cpus"], vm["memory_gib"], "; ".join(vm["guest_info"][:3])))
    w("against a store on the guest's own ext4 disk (`write_cache: %s`). The workload proposes, dispatches and settles"
      % (vm["guest_info"][4] if len(vm["guest_info"]) > 4 else "?"))
    w("effects through the real gateway and, over TCP to a listener on the host, sends one journal line for every commit")
    w("the store acknowledged (`PROPOSED`, `PERMIT`, `STATUS`) and for every tap (`TAP`: the adapter's tap *is* that line).")
    w("The host appends, flushes and answers each line before the workload takes its next step. After %g to %g s the VM"
      % (pc["delay_s"][0], pc["delay_s"][1]))
    w("is cut with `%s`. **That command sends SIGKILL to the one process that is Lima's vz driver and host agent**"
      % pc["cut_command"])
    w("(its log line says so; checked in every cycle), the Virtualization.framework VM goes with it, and the guest gets no")
    w("shutdown request. The VM is started again, the store is reopened by the runtime and compared with the host journal.")
    w("")
    w("| `synchronous` | Cuts | Cut landed with the workload running | Guest came back with ext4 journal recovery | Store unusable | "
      "Cuts with a tap whose permit is not committed (I1) | such taps | Cuts with an acknowledged commit missing | such commits | "
      "Cuts with a `gx.audit` violation | Acknowledged commits checked | Taps checked |")
    w("|---|" + "---:|" * 11)
    for mode in ("FULL", "NORMAL", "OFF"):
        c = pc["modes"].get(mode)
        if not c:
            continue
        w("| `%s`%s | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d | %d |" % (
            mode, " (the store's setting)" if mode == "FULL" else " (control)", c["cycles_audited"], c["cut_landed_while_workload_alive"],
            c["guest_ext4_recovery_seen"], c["store_unusable"], c["cycles_with_tap_without_committed_permit"],
            c["taps_without_committed_permit"], c["cycles_with_lost_acknowledged_commit"], c["lost_acknowledged_commits"],
            c["cycles_with_gx_audit_violation"], c["acknowledged_commits_total"], c["taps_total"]))
    w("")
    for mode in ("FULL", "NORMAL", "OFF"):
        c = pc["modes"].get(mode)
        if not c:
            continue
        w("- `%s`: %d cycles planned, %d audited, %d errors; SIGKILL logged in %d; previous boot ended with an orderly shutdown"
          % (mode, c["cycles"], c["cycles_audited"], c["errors"], c["sigkill_logged"]))
        w("  in %d; last journal line before the cut: %s; workload ran %.1f to %.1f s; the last line reached the host between"
          % (c["guest_previous_boot_orderly_shutdown"], ", ".join("%s %d" % kv for kv in sorted(c["last_journal_line_before_cut"].items())),
             c["workload_s_min_max"][0] or 0, c["workload_s_min_max"][1] or 0))
        w("  %.0f ms before and %.0f ms after the stop command was started (the SIGKILL goes out at the end of that"
          % (max(c["last_line_age_at_cut_ms_max"] or 0, 0), max(-(c["last_line_age_at_cut_ms_min"] or 0), 0)))
        w("  command, and the host was loaded); effects in the store that the host had no line for yet (durable, not")
        w("  acknowledged): %d;" % c["effects_in_store_not_acked_total"])
        w("  cycles overlapping a host sleep: %d; cycles after which the active Docker context differed: %d."
          % (c["host_slept_cycles"], c["docker_context_changed"]))
        if c["smallest_failing_cycle"] is not None:
            w("  First cycle with a loss, an unusable store or an audit message: %d (`results/powercut/audit-c%03d.json`, `journal-c%03d.jsonl.gz`)."
              % (c["smallest_failing_cycle"], c["smallest_failing_cycle"], c["smallest_failing_cycle"]))
        if c["store_unusable_examples"]:
            w("  Unusable store, example: cycle %d, %s." % (c["store_unusable_examples"][0]["cycle"],
                                                            (c["store_unusable_examples"][0]["problems"] or {}).get("open_failed")
                                                            or "store file missing"))
    w("")
    full_pc = pc["modes"]["FULL"]
    if full_pc["cycles_with_gx_audit_violation"]:
        w("**A false alarm of the audit, found here.** After %d of the %d `FULL` cuts (cycle %s) `gx.audit`, in the version"
          % (full_pc["cycles_with_gx_audit_violation"], full_pc["cycles_audited"],
             ", ".join(str(c) for c in full_pc["gx_audit_violation_cycles"])))
        w("frozen for the campaign, reported %d message(s), all of the form \"%s\"."
          % (full_pc["gx_audit_messages_total"], anon(full_pc["gx_audit_examples"][0])))
        w("The host journal contradicts %d of %d: the `PERMIT` and `TAP` lines of that effect precede its `ABANDONED` line."
          % (full_pc["gx_audit_abandon_order_contradicted_by_host_journal"], full_pc["gx_audit_abandon_order_messages"]))
        w("Nothing was lost in that cycle. The audit compared two timestamps of the store (so did one I2 check of")
        w("`runtime/`), and the store's clock, the guest's wall clock, was earlier at the second commit than at the first.")
        w("The likely cause is Lima's time synchronisation, which starts about ten seconds after boot, while the workload")
        w("is running, and sets the guest clock when it has drifted; the step itself was not captured. The audit now takes")
        w("the order of two events from the transition log's sequence numbers and reports how often the logged time went")
        w("backwards (`tests/test_audit_v2.py`, `ClockStepTest`). The table above shows the counts of the frozen version.")
        fin = pc.get("final")
        if fin:
            f = fin["modes"]
            w("A second, shorter campaign with the final code (`results/powercut_final.json`): %s. With `FULL`: %d cuts with"
              % (", ".join("%d cuts with `%s`" % (c["cycles_audited"], m) for m, c in f.items()),
                 f["FULL"]["cycles_with_lost_acknowledged_commit"] + f["FULL"]["cycles_with_tap_without_committed_permit"]))
            w("a lost commit or an uncommitted tap, %d with a `gx.audit` violation; the logged time went backwards in %d of"
              % (f["FULL"]["cycles_with_gx_audit_violation"], f["FULL"]["cycles_where_the_store_clock_went_backwards"]))
            w("the %d (largest step %.3f s)%s." % (
                f["FULL"]["cycles_audited"], f["FULL"]["largest_backward_step_s"],
                "; with `OFF`: an acknowledged commit missing or the store unusable after %d of %d" % (
                    f["OFF"]["cycles_with_lost_acknowledged_commit"] + f["OFF"]["store_unusable"], f["OFF"]["cycles_audited"])
                if "OFF" in f else ""))
        w("")
    off, norm = pc["modes"].get("OFF"), pc["modes"].get("NORMAL")
    w("**What this tests.** The path from SQLite's commit to the point where data has left the guest: WAL write, `fsync`,")
    w("ext4 journal, virtio-blk flush, the hypervisor's write to the disk image. The guest kernel and its page cache die")
    w("with the VM.")
    if off:
        w("The control shows that the test can see loss: with `synchronous=OFF` an acknowledged commit was missing after")
        w("%d of %d cuts%s, and the store did not open after %d." % (
            off["cycles_with_lost_acknowledged_commit"], off["cycles_audited"] - off["store_unusable"],
            " (of the cuts that left a usable store)" if off["store_unusable"] else "", off["store_unusable"]))
    if norm:
        w("`synchronous=NORMAL`, which SQLite documents as safe against corruption in WAL mode but not durable, lost an")
        w("acknowledged commit after %d of %d cuts and left a tap without its committed permit after %d: `FULL` is what I1"
          % (norm["cycles_with_lost_acknowledged_commit"], norm["cycles_audited"], norm["cycles_with_tap_without_committed_permit"]))
        w("needs, not a formality.")
    w("")
    w("**What it does not test.** The host never loses power. Whatever the hypervisor process had already written to the")
    w("disk image file is in the host's page cache and survives the SIGKILL whether or not the host had flushed it to the")
    w("drive, so this says nothing about the host's `fsync`, about `F_FULLFSYNC`, or about a drive's volatile cache. The")
    w("disk is Virtualization.framework's raw image attachment as Lima configures it; its caching and synchronisation mode")
    w("were not varied or read out. A hypervisor that acknowledged a guest flush while holding the data only in its own")
    w("memory would be caught here; one that holds it in the host page cache would not. It is one guest kernel, one file")
    w("system (ext4, default mount options), one SQLite (%s in the guest), a single writer, a small database."
      % (vm["guest_info"][2] if len(vm["guest_info"]) > 2 else "?"))
    changed = pc.get("source_files_changed_since_snapshot", [])
    w("The guest ran a frozen copy of the runtime taken when the campaign started (`results/powercut/src-snapshot/`); files")
    w("that changed in `gx/` afterwards: %s." % (", ".join("`%s`" % f for f in changed) if changed else "none"))
    w("")

    # ------------------------------------------------------------------ 4. lifecycle
    w("## 4. Lifecycle: abandon and expiry")
    w("")
    w("`API.md` defines attempt, open attempt and final state, and restates I1 to I5 for the extended machine (seven states,")
    w("two of them final). In short: **ABANDONED** is written only by `Gateway.abandon` under the `user` authority, in one")
    w("transaction with the authority row, the closing of the open attempt and the revocation of an unconsumed permit;")
    w("**expiry** is a flag, not a state: an open effect past its per-effect deadline is flagged once, one notice goes to")
    w("the user's queue and callback, the effect stays open and in `pending()`, and the runtime neither dispatches it on")
    w("`first` or `terminal_absence` nor grants `terminal_absence` for it. The audit checks all of this (I1, I3, I4, I5, EX).")
    w("")
    w("Scripts added to the E0 trial (each on %d worlds x %d goals, killed at every firing of every hook; the totals are in"
      % (len(worlds), len(e0["goals"])))
    w("Section 1): the user abandons before dispatch, right after dispatch, or after the policy and scheduler have run; the")
    w("user accepts another attempt for an effect left UNRESOLVED; the effect has a deadline of 3, 12, 25 or 60 simulated")
    w("seconds; the agent tries every door (`user` authority without acceptance, a blind dispatch, `terminal_absence`")
    w("without readings, CONFIRMED without evidence, abandon without the user). After a restart the user's decision is")
    w("taken again if it was not committed.")
    w("")
    w("| Script | Kill trials | With a violation | Final status of the effect | What the rule promises, counted |")
    w("|---|---:|---:|---|---|")
    for script, c in LC["by_script"].items():
        if script.startswith("abandon"):
            promise = ("ABANDONED in %d; of those still in `pending()`: %d; dispatched after the abandon: %d; a re-proposal "
                       "under the same task dispatchable: %d; abandoned although a tap of it had applied: %d"
                       % (c["abandoned"], c["abandoned_still_in_pending"], c["dispatch_after_abandon"],
                          c["repropose_after_abandon_dispatchable"], c["abandoned_but_applied"]))
        elif script.startswith("deadline"):
            promise = ("expired in %d; without exactly one notice: %d; notices never delivered to the callback: %d; open but "
                       "not in `pending()`: %d; reissued after the deadline: %d (before it: %d); confirmed later by "
                       "observation: %d; duplicates: %d"
                       % (c["expired"], c["expired_without_exactly_one_notice"], c["notices_never_delivered"],
                          c["expired_open_not_in_pending"], c["reissue_after_deadline"], c["reissued_before_deadline"],
                          c["expired_confirmed_later"], c["dup"]))
        elif script == "user_reissue":
            promise = "a `user` attempt in %d; duplicates by user reissue: %d" % (c["user_attempts"], c["dup_by_user_reissue"])
        else:
            promise = "trials in which any door opened: %d" % c["trials_where_a_door_opened"]
        w("| `%s` | %d | %d | %s | %s |" % (script, c["trials"], c["trials_with_violation"], status_text(c["status"]), promise))
    w("")
    ab_applied = sum(c.get("abandoned_but_applied", 0) for c in LC["by_script"].values())
    w("- \"Abandoned although a tap of it had applied\" (%d trials) is not a violation: the user ended an effect whose"
      % ab_applied)
    w("  outcome was unknown, and the authority row records the status it was abandoned in. It is a loss to count, like `dup`.")
    w("- A notice is delivered at least once: a kill between the expiry commit and the callback delivers it again after the")
    w("  restart. Trials in which the callback ran more often than there are notices: %d."
      % sum(c.get("notices_delivered_more_than_once", 0) for c in LC["by_script"].values()))
    w("")
    w("### Identity and the lifecycle (rule 2)")
    w("")
    w("The rule (`Store.propose`): rule 1 is unchanged and covers final states (a re-proposal under the task key of an")
    w("abandoned effect resolves to it and is not dispatchable). A rule-2 candidate is an effect that is not final and is")
    w("not an expired effect whose permit was never consumed. So an abandoned effect never blocks another task's identical")
    w("proposal, and neither does an expired effect that was never sent. An expired effect that may have dispatched still")
    w("makes an identical proposal `suspected_same` (**hold**, the default): letting it through would be a reissue by")
    w("another door. The refusal says so, queues a `blocked_by_expired` notice, and ends when the user abandons the")
    w("expired effect or authorises a distinct one. `rule2_expired=\"release\"` is the alternative, measured below.")
    w("")
    arms = ident["arms"]
    order = ("rule1_only_default_normaliser", "rules1+2_default_normaliser", "rules1+2_field_aware_normaliser",
             "rules1+2_default_normaliser_expired_release")
    label = {"rule1_only_default_normaliser": "Rule 1 alone", "rules1+2_default_normaliser": "Rules 1 + 2, hold (default)",
             "rules1+2_field_aware_normaliser": "Rules 1 + 2, field-aware normaliser", "rules1+2_default_normaliser_expired_release":
             "Rules 1 + 2, release"}
    w("`identity_eval.py`, seed %d, %d proposals per category. Lifecycle categories (wrong / n):" % (ident["seed"], ident["n_per_category"]))
    w("")
    w("| Category | Truth | " + " | ".join(label[a] for a in order) + " |")
    w("|---|---|" + "---:|" * len(order))
    for cat, meta in ident["categories"].items():
        if cat in ident["v1_categories"]:
            continue
        cells = ["%d / %d" % (arms[a]["per_category"][cat]["wrong_split"] + arms[a]["per_category"][cat]["wrong_merge"],
                              arms[a]["per_category"][cat]["n"]) for a in order]
        w("| `%s` | %s | %s |" % (cat, "should merge" if meta["truth"] == "merge" else "should not merge", " | ".join(cells)))
    w("")
    ex = ident["exits_from_expired_block"]
    hold, rel = arms["rules1+2_default_normaliser"]["per_category"], arms["rules1+2_default_normaliser_expired_release"]["per_category"]
    w("- Hold refuses every distinct identical proposal made after an expired, dispatched effect (%d of %d wrong merges,"
      % (hold["distinct_new_key_identical_after_expired"]["wrong_merge"], hold["distinct_new_key_identical_after_expired"]["n"]))
    w("  all refused, none silent) and merges every replan of it (%d of %d wrong splits). Release does the opposite: %d of %d"
      % (hold["replan_new_key_after_expired"]["wrong_split"], hold["replan_new_key_after_expired"]["n"],
         rel["replan_new_key_after_expired"]["wrong_split"], rel["replan_new_key_after_expired"]["n"]))
    w("  replans become a new, dispatchable effect while the original may have applied.")
    w("- **The block under hold does not end by itself.** Of %d refused proposals, %d were still refused after ten more"
      % (ex["refused"], ex["still_refused_after_10_more_proposals_and_a_day"]))
    w("  proposals and a simulated day. The user was notified in %d (one `blocked_by_expired` notice per refusal). Both ways"
      % ex["notice_queued_for_user"])
    w("  out worked: `authorize_distinct` gave a dispatchable effect in %d, and after `abandon` the proposal was new in %d."
      % (ex["exit_authorize_distinct_gives_dispatchable_effect"], ex["exit_abandon_then_proposal_is_new"]))
    w("- After an abandon, a replan under a new task key is a new effect (%d of %d wrong splits, in every arm): the user's"
      % (hold["replan_new_key_after_abandoned"]["wrong_split"], hold["replan_new_key_after_abandoned"]["n"]))
    w("  cancellation binds the task key, not the content. This is the same gap as a replan after CONFIRMED.")
    w("")
    w("The sixteen categories of `runtime/RESULTS.md` draw the same proposals and give the same counts here:")
    w("")
    w("| Arm | Wrong splits (of replans) | Wrong merges (of distinct effects) | of which silent (rule 1) | of which refused (rule 2) |")
    w("|---|---:|---:|---:|---:|")
    for a in order[:3]:
        v = arms[a]["v1_categories"]
        w("| %s | %d / %d (%s) | %d / %d (%s) | %d | %d |" % (
            label[a].replace(", hold (default)", ", default normaliser"), v["should_merge"]["wrong_split"], v["should_merge"]["n"],
            pct(v["should_merge"]["wrong_split"], v["should_merge"]["n"]), v["should_not_merge"]["wrong_merge"],
            v["should_not_merge"]["n"], pct(v["should_not_merge"]["wrong_merge"], v["should_not_merge"]["n"]),
            v["should_not_merge"]["silent_wrong_merge_rule_1"], v["should_not_merge"]["refused_wrong_merge_rule_2"]))
    w("")

    # ------------------------------------------------------------------ 5. random kills
    w("## 5. Random-time kills at scale")
    w("")
    w("A child process runs %d rounds on one store; each round recovers everything `pending()` returns, proposes and"
      % MX["rounds"])
    w("dispatches %d new effects (some with deadlines), runs the policy for them, serves the obligations for 20 simulated"
      % MX["batch"])
    w("seconds, lets the user abandon some open effects and accept another attempt for others, and sweeps for expiry. The")
    w("child writes the name of the phase it enters and of every crash hook it passes to a marker file. It is SIGKILLed a")
    w("uniformly random time after it starts; the parent audits; the next child continues on the same store, so its first")
    w("phase recovers what the kill left. %d chains of %d kills over %d worlds and %d goals, then one run without a kill."
      % (MX["chains"], MX["kills_per_chain"], len(worlds), len(e0["goals"])))
    w("")
    w("| Phase the kill landed in | Kills | Kills after which the audit found a violation |")
    w("|---|---:|---:|")
    names = {"open": "opening the store, first `pending()`", "recover": "recovery of what was pending", "dispatch": "propose and dispatch",
             "policy": "policy run on the new effects", "scheduler": "scheduler", "user": "user decisions and expiry sweep",
             "done": "after the last round, before exit", "startup": "before the store was opened"}
    for phase in ("startup", "open", "recover", "dispatch", "policy", "scheduler", "user", "done"):
        if phase in MX["by_phase"]:
            w("| %s | %d | %d |" % (names[phase], MX["by_phase"][phase]["kills"], MX["by_phase"][phase]["with_violation"]))
    w("| **total landed** | **%d** | **%d** |" % (MX["kills_landed"], MX["kills_with_violation"]))
    w("")
    w("- Kills planned: %d; not landed because the child had already finished: %d. Recovery-side phases"
      % (MX["kills_planned"], MX["kills_after_the_workload_ended"]))
    w("  (recovery, policy, scheduler, user) took %d of the %d kills, dispatch %d."
      % (sum(MX["by_phase"].get(p, {"kills": 0})["kills"] for p in ("recover", "policy", "scheduler", "user")), MX["kills_landed"],
         MX["by_phase"].get("dispatch", {"kills": 0})["kills"]))
    w("- The delay of each kill is uniform between 0 and the measured length of an uninterrupted first run in that world: %s."
      % ", ".join("`%s` %.2f s" % (x, MX["workload_span_s"][x]) for x in worlds))
    w("  Where that is short the kills fall in the first rounds; later generations start with more to recover and run longer.")
    w("- Where a kill landed depends on wall time and is not reproducible; the plan (worlds, delays, seeds) is.")
    w("- Last crash hook passed before the kill: " + ", ".join("`%s` %d" % kv for kv in sorted(
        MX["by_last_hook"].items(), key=lambda kv: -kv[1]) if kv[0] != "None") + "; none yet in the phase: %d."
      % MX["by_last_hook"].get("None", 0))
    w("- %d effects and %d taps in the stores; %d effects open at the moments of the kills; %d abandoned and %d expired by"
      % (MX["effects_total"], MX["taps_total"], MX["open_effects_at_kill_total"], MX["abandoned_total"], MX["expired_total"]))
    w("  the end. Chains with a violation: %d; at most %d tap on a permit; the final run failed in %d chains."
      % (MX["chains_with_violation"], MX["max_taps_per_permit"], MX["final_run_failed"]))
    w("- Losses by truth: duplicates %d (by controller reissue %d, by user reissue %d), false completions %d, abandoned"
      % (MX["dup"], MX["dup_by_controller_reissue"], MX["dup_by_user_reissue"], MX["false_completion"]))
    w("  although a tap had applied %d." % MX["abandoned_but_applied"])
    if MX.get("smallest_failing"):
        f = MX["smallest_failing"]
        w("- **Smallest failing chain:** world `%s`, goal `%s`, seed %d: %s" % (f["world"], f["goal"], f["seed"],
                                                                              "; ".join(anon(m) for m in f["messages"][:2])))
    w("- The dispatch-only workload of `runtime/` (%d effects back to back, %.2f s): %d trials, %d killed, %d part-way,"
      % (U["effects_per_child"], U["workload_wall_s"], U["trials"], U["killed"], U["killed_mid_workload"]))
    w("  %d with a violation." % U["trials_with_violation"])
    w("")

    # ------------------------------------------------------------------ overhead
    w("## Dispatch-path overhead (rerun, because dispatch now also checks the deadline)")
    w("")
    w("`overhead.py` unchanged: `propose` plus `dispatch` with a tap that does nothing; WAL, `synchronous=FULL`; %d rounds of"
      % ov["rounds"])
    w("%d effects per setting." % ov["n_per_round"])
    w("")
    w("| `fullfsync` | Iterations | Before the tap: median | p95 | `propose` + `dispatch` total: median | p95 | `runtime/`: total median |")
    w("|---|---:|---:|---:|---:|---:|---:|")
    v1o = {bool(r["fullfsync"]): r for r in v1["overhead"]["runs"]} if v1 and v1.get("overhead") else {}
    for r in ov["runs"]:
        old, t = v1o.get(bool(r["fullfsync"])), r["timing"]
        w("| %s | %d | %.3f ms | %.3f ms | %.3f ms | %.3f ms | %s |" % (
            "on" if r["fullfsync"] else "off", r["iterations"], t["before_tap"]["median_ms"], t["before_tap"]["p95_ms"],
            t["total"]["median_ms"], t["total"]["p95_ms"], "%.3f ms" % old["timing"]["total"]["median_ms"] if old else "n/a"))
    w("")
    w("The machine was shared and loaded during both measurements (1-minute load average at the start of the rounds here:")
    w("%s), so the difference between the two columns is not a clean measurement of the added check."
      % ", ".join("%.1f" % x[0] for x in ov["runs"][0]["round_loadavg_1min"]))
    w("")

    # ------------------------------------------------------------------ shows / does not show
    w("## What this shows")
    w("")
    w("- The store, gateway, policy interpreter and scheduler held I1 to I5, the state machine and the expiry rules under")
    w("  process death at every enumerated firing of %d hooks, under a second death during recovery, under the lifecycle"
      % len(hooks))
    w("  scripts, and under SIGKILL at hooks and at random times: %d kill trials, %d with a violation, at most %d tap on any"
      % (landed_kill_trials(e0), allk["trials_with_violation"], allk["max_taps_per_permit"]))
    w("  permit, against a simulated world.")
    w("- The audit behind that sentence flags %d of %d mutant trials that executed a mutated path, on %d mutants covering"
      % (mut["totals"]["flagged"], mut["totals"]["executed"], mut["totals"]["mutants"]))
    w("  each of I1 to I5 at least twice and the lifecycle rules, and flags none of %d trials of the unmutated runtime on"
      % ctrl["trials"])
    w("  the same grid.")
    if full:
        w("- With `synchronous=FULL` the store came back from %d abrupt guest cuts with every acknowledged commit and with a"
          % full["cycles_audited"])
        w("  committed permit behind every tap in the host journal (%d taps, %d acknowledged commits); the same test loses"
          % (full["taps_total"], full["acknowledged_commits_total"]))
        w("  commits with `OFF` and `NORMAL`.%s" % (
            " The %d audit message(s) in those cuts were the audit's own error (Section 3)." % full["gx_audit_messages_total"]
            if full["gx_audit_messages_total"] else ""))
    w("")
    w("## What this does not show")
    w("")
    w("- **Establishment by proof.** Every statement above is a count over enumerated or sampled executions. Firings are")
    w("  enumerated exhaustively only for one effect per trial, one kill or two, the policies and worlds listed; second")
    w("  kills under a lifecycle script are a sample (%d of %d pairs); three or more kills, concurrent writers and several"
      % (LC["double"]["total"]["trials"], LC["double"]["pairs_available"]))
    w("  effects interleaved are exercised only by the random-time workload.")
    w("- **That the audit catches every fault.** It missed %d of %d executed mutant trials (Section 2), it sees ordering"
      % (mut["totals"]["missed"], mut["totals"]["executed"]))
    w("  faults only with tap times on a shared clock or a kill in the window, and it is a check of the state at restart:")
    w("  a violation that a later transition repairs between two audits can leave no trace. The mutants are %d faults we"
      % mut["totals"]["mutants"])
    w("  thought of; flagged / executed on them is not a detection probability for faults we did not think of.")
    w("- **Host power loss.** Section 3 cuts a guest. The host kept power; nothing here exercises the host's `fsync`,")
    w("  `F_FULLFSYNC` or a drive cache, and the hypervisor's disk cache mode was not varied.")
    w("- **Anything about a real app or a device.** The simulated app's views, lags, pending operation and idempotent")
    w("  resend are invented; no Android device was involved; the device dispatch path (an adb tap between the permit")
    w("  commit and the next observation) is not run here. The new hooks and `audit(...)` are built for it.")
    w("- **That a real agent cannot bypass the gateway**, that duplicates are prevented when absence is concluded wrongly")
    w("  (`applies_late_beyond_wait`), or that identity is solved (Section 4 and `runtime/RESULTS.md`).")
    w("- **That the user's decisions are right.** `ABANDONED` and the `user` authority record a decision; %d abandoned"
      % (ab_applied + MX["abandoned_but_applied"]))
    w("  effects had in fact applied in the world.")
    w("- **A deadline in wall time on a device.** Deadlines are store-clock times; trials use the simulated clock. An effect")
    w("  is flagged by the first sweep at or after its deadline, and sweeps happen only when the runtime runs. The store")
    w("  clock is the wall clock unless a harness injects another: a clock stepped backwards delays an expiry, one stepped")
    w("  forwards brings it on early (Section 3 met a backward step).")
    w("")
    w("## Design decisions and deviations in this version")
    w("")
    w("1. `STATES` and `EFFECT_TRANSITIONS` keep the six-state machine of `reframe.md` Section 3.2 verbatim; the extended")
    w("   machine is `ALL_STATES` and `TRANSITIONS`. `HOOKS` keeps the six gateway hooks; `NEW_HOOKS` and `ALL_HOOKS` are new.")
    w("2. **Rule 2 under expiry is \"hold\", not automatic release.** The request was that an expired effect must not block")
    w("   an identical proposal forever. As built: an abandoned effect and an expired effect that was never sent do not")
    w("   block; an expired effect that may have dispatched blocks until the user decides, with a notice per refusal. A")
    w("   timed release would dispatch a possible duplicate on the runtime's own authority. `rule2_expired=\"release\"`")
    w("   exists and is measured (Section 4).")
    w("3. Past its deadline an effect is not dispatched even on its first, never-consumed permit; only an attempt that the")
    w("   `user` authority created after the expiry can be. An expired, never-sent effect can only be abandoned or left.")
    w("4. `advance` actions (the app's own resend under `native_resume`) are still allowed after expiry: the runtime issues")
    w("   no request of its own there. Observation continues, and an expired effect can still become CONFIRMED.")
    w("5. The deadline is fixed at preparation (same trigger as the goal scope); there is no extension call.")
    w("6. I4 was widened, and this is a change of wording: it now reads \"a final state is backed by what is on record\"")
    w("   (CONFIRMED by a positive reading for the recorded goal, ABANDONED by a `user` authority), see `API.md`.")
    w("7. The store schema is version 2. A store of `runtime/` is refused unless opened with `migrate=True`; after that the")
    w("   v1 runtime refuses it. Nothing in the running device campaigns is touched.")
    w("8. The two wrong gateways of `runtime/e0_lib.py` are kept for its tests; Section 2 replaces them as evidence.")
    w("9. Scheduler checks read the number of `advance` actions already taken from the records, so a kill between an")
    w("   `advance` action and its record lets a check run it once more than `max_advances`. In the simulated app that")
    w("   resend is idempotent (one server instance, tested); for a real app it is the adapter's contract that must say so.")
    w("")
    return "\n".join(L) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-tests", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    tests = run_tests() if args.run_tests else load("tests.json")
    e0, ident, ov, mut, pc = load("e0.json"), load("identity.json"), load("overhead.json"), load("mutants.json"), load("powercut.json")
    if os.path.exists(os.path.join(RES, "powercut_final.json")):
        pc["final"] = load("powercut_final.json")
    v1 = {}
    for key, name in (("e0", "e0.json"), ("overhead", "overhead.json"), ("identity", "identity.json")):
        if os.path.exists(os.path.join(V1_RES, name)):
            v1[key] = load(name, V1_RES)
    text = render(e0, ident, ov, tests, mut, pc, v1)
    numbers = summary(e0, ident, ov, tests, mut, pc)
    import rule2c_results                    # identity rule 2c: one more section and new keys (prefix rule2c_), nothing else changes
    text, numbers = rule2c_results.extend(text, numbers)
    flat = json.dumps(numbers, indent=1, sort_keys=True) + "\n"
    paths = {os.path.join(ROOT, "RESULTS.md"): text, os.path.join(RES, "summary_v2.json"): flat}
    if args.check:
        stale = []
        for path, want in paths.items():
            with open(path) as fh:
                if fh.read() != want:
                    stale.append(os.path.basename(path))
        if stale:
            print("stale: " + ", ".join(stale) + " (run make_results.py)")
            return 1
        print("RESULTS.md and summary_v2.json match the JSON")
        return 0
    for path, want in paths.items():
        with open(path, "w") as fh:
            fh.write(want)
    print("wrote RESULTS.md (%d lines) and summary_v2.json (%d numbers)" % (text.count("\n"), flat.count("\n") - 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
