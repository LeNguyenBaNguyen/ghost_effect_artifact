#!/usr/bin/env python3
"""Numbers and the RESULTS.md section for identity rule 2c (`Gateway(rule2_confirmed_window_s=W)`).

make_results.py calls `extend(text, summary)` after it has rendered everything else, so RESULTS.md and
results/summary_v2.json get one more section and new keys (all prefixed `rule2c_`); no existing key or line changes.

    python3 rule2c_results.py --run-tests    # run the unit tests again, write results/tests_rule2c.json
    python3 rule2c_results.py --compare      # compare the reruns made with the new code against the recorded results
    python3 rule2c_results.py                # print the numbers

Inputs: results/e0_rule2c.json (e0_rule2c.py), results/identity_rule2c.json (identity_eval.py --rule2c),
results/tests_rule2c.json, results/rule2c_reruns.json (this script).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")
CHECKS = ("I1", "I2", "I3", "I4", "I5", "SM", "EX")


def _load(name):
    path = os.path.join(RES, name)
    if not os.path.exists(path):
        return None
    with open(path) as fh:
        return json.load(fh)


def run_tests():
    t0 = time.time()
    proc = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"Ran (\d+) tests? in ([0-9.]+)s", proc.stderr)
    per_file = {}
    for name in sorted(os.listdir(os.path.join(ROOT, "tests"))):
        if name.startswith("test_") and name.endswith(".py"):
            p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", name], cwd=ROOT, capture_output=True, text=True)
            mm = re.search(r"Ran (\d+) tests?", p.stderr)
            per_file[name] = {"ran": int(mm.group(1)) if mm else 0, "ok": p.returncode == 0}
    old = _load("tests.json") or {}
    out = {"command": "python3 -m unittest discover -s tests", "ran": int(m.group(1)) if m else 0, "ok": proc.returncode == 0,
           "unittest_seconds": float(m.group(2)) if m else None, "wall_seconds": round(time.time() - t0, 2), "tests_per_file": per_file,
           "new_file": "test_rule2_confirmed_window.py", "new_tests": per_file.get("test_rule2_confirmed_window.py", {}).get("ran", 0),
           "recorded_before_in_tests_json": old.get("ran"),
           "old_files_same_count_and_ok": all(per_file.get(f, {}).get("ran") == n and per_file[f]["ok"]
                                              for f, n in (old.get("tests_per_file") or {}).items())}
    with open(os.path.join(RES, "tests_rule2c.json"), "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
    return out


def compare_reruns():
    """Reruns made with the new code and the option off, against the recorded results."""
    out = {}
    ident_old = os.path.join(RES, "identity.json")
    proc = subprocess.run([sys.executable, "identity_eval.py", "--out", os.path.join(RES, "_identity_regen.json")], cwd=ROOT, capture_output=True, text=True)
    regen = os.path.join(RES, "_identity_regen.json")
    sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
    out["identity_json_regenerated_byte_identical"] = proc.returncode == 0 and sha(regen) == sha(ident_old)
    os.remove(regen)
    old, new = _load("mutants.json"), _load("mutants_rerun_with_rule2c_code.json")
    if old and new:
        keys = ("trials", "executed", "flagged", "missed", "aborted")
        def table(m):
            src = m.get("mutants", m)
            return {name: {k: v.get(k) for k in keys if isinstance(v, dict) and k in v} for name, v in src.items() if isinstance(v, dict)}
        a, b = table(old), table(new)
        diff = sorted(n for n in set(a) | set(b) if a.get(n) != b.get(n))
        out["mutants_rerun"] = {"mutants_compared": len(set(a) & set(b)), "identical_counts": not diff, "differing": diff,
                                "totals_old": old.get("totals"), "totals_new": new.get("totals"),
                                "control_old": {k: (old.get("control_unmutated") or {}).get(k) for k in ("trials", "flagged", "executed", "aborted")},
                                "control_new": {k: (new.get("control_unmutated") or {}).get(k) for k in ("trials", "flagged", "executed", "aborted")}}
        out["mutants_rerun"]["identical_counts"] = bool(out["mutants_rerun"]["identical_counts"] and old.get("totals") == new.get("totals")
                                                        and out["mutants_rerun"]["control_old"] == out["mutants_rerun"]["control_new"])
    old, new = _load("e0.json"), _load("e0_rerun_with_rule2c_code.json")
    if old and new:
        def pick(e):
            a = e.get("all_kill_trials") or {}
            c = (e.get("control") or {}).get("total") or {}
            return {"kill_trials": a.get("trials"), "kill_trials_with_violation": a.get("trials_with_violation"),
                    "kill_trials_by_kind": {k: a.get(k) for k in ("at_hooks_in_process", "at_hooks_sigkill", "random_time_sigkill")},
                    "max_taps_per_permit": a.get("max_taps_per_permit"), "per_invariant": e.get("per_invariant"),
                    "control_trials": c.get("trials"), "control_trials_with_violation": c.get("trials_with_violation"),
                    "control_dup": c.get("dup"), "control_false_completion": c.get("false_completion"), "control_status": c.get("status")}
        # The at-hook trials are a fixed enumeration; the number of random-time SIGKILLs that land depends on timing.
        det = lambda p: {k: v for k, v in p.items() if k != "kill_trials"} | {"kill_trials_by_kind": {k: v for k, v in p["kill_trials_by_kind"].items() if k != "random_time_sigkill"}}
        out["e0_rerun"] = {"old": pick(old), "new": pick(new), "identical": det(pick(old)) == det(pick(new)),
                           "compared": "at-hook kill trials (in-process and SIGKILL), violations per invariant, max taps per permit, the no-kill controls",
                           "not_compared": "the number of random-time SIGKILLs that landed (timing dependent)",
                           "arguments": "--lifecycle-double 10000 --chains 400 (as recorded in RESULTS.md)"}
        other = _load("e0_rerun_default_args_with_rule2c_code.json")
        if other:
            out["e0_rerun_default_arguments"] = pick(other)
    with open(os.path.join(RES, "rule2c_reruns.json"), "w") as fh:
        json.dump(out, fh, indent=1, sort_keys=True)
    return out


def numbers() -> dict:
    n = {}
    e0, ident, tests, reruns = _load("e0_rule2c.json"), _load("identity_rule2c.json"), _load("tests_rule2c.json"), _load("rule2c_reruns.json")
    if e0:
        t = e0["totals"]
        n.update(rule2c_window_s=e0["window_s"], rule2c_e0_kill_trials=t["trials"], rule2c_e0_kills_reached=t["kills_reached"],
                 rule2c_e0_trials_with_violation=t["trials_with_violation"], rule2c_e0_max_taps_per_permit=t["max_taps_per_permit"],
                 rule2c_e0_raise_trials=e0["by_mode"]["raise"]["trials"], rule2c_e0_sigkill_trials=e0["by_mode"]["sigkill"]["trials"],
                 rule2c_e0_sigkill_trials_with_violation=e0["by_mode"]["sigkill"]["trials_with_violation"],
                 rule2c_e0_control_trials=e0["controls_no_kill"]["trials"],
                 rule2c_e0_control_trials_with_violation=e0["controls_no_kill"]["trials_with_violation"],
                 rule2c_e0_around_refusal_trials=e0["around_the_refusal"]["trials"],
                 rule2c_e0_around_refusal_trials_with_violation=e0["around_the_refusal"]["trials_with_violation"],
                 rule2c_e0_around_user_separation_trials=e0["around_the_user_separation"]["trials"],
                 rule2c_e0_around_user_separation_trials_with_violation=e0["around_the_user_separation"]["trials_with_violation"],
                 rule2c_e0_refused_handle_dispatched=t["refused_handle_dispatched"],
                 rule2c_e0_third_proposal_created_effect=t["third_proposal_created_effect"],
                 rule2c_e0_trials_with_path_error=t["trials_with_path_error"], rule2c_e0_dup=t["dup"],
                 rule2c_e0_fewer_instances_than_wanted=t["missing"],
                 rule2c_e0_confirmed_with_fewer_instances_than_wanted=t["confirmed_but_missing"],
                 rule2c_e0_hooks_never_fired=len(e0["hooks_never_fired"]))
        for c in CHECKS:
            n["rule2c_e0_violations_" + c] = t["violations"][c]
        for key, v in e0["by_world_and_variant"].items():
            k = key.replace("|", "_")
            n["rule2c_e0_%s_trials" % k] = v["trials"]
            n["rule2c_e0_%s_trials_with_violation" % k] = v["trials_with_violation"]
            n["rule2c_e0_%s_confirmed_with_fewer_instances_than_wanted" % k] = v["confirmed_but_missing"]
    if ident:
        n["rule2c_identity_n_per_category"] = ident["n_per_category"]
        for arm, tag in (("rules1+2_window_off", "off"), ("rules1+2+2c_window_on", "on")):
            r = ident["arms"][arm]
            n["rule2c_identity_%s_wrong_splits" % tag] = r["should_merge"]["wrong_split"]
            n["rule2c_identity_%s_should_merge_n" % tag] = r["should_merge"]["n"]
            n["rule2c_identity_%s_wrong_merges" % tag] = r["should_not_merge"]["wrong_merge"]
            n["rule2c_identity_%s_should_not_merge_n" % tag] = r["should_not_merge"]["n"]
            n["rule2c_identity_%s_wrong_merges_silent" % tag] = r["should_not_merge"]["silent_wrong_merge_rule_1"]
            n["rule2c_identity_%s_wrong_merges_refused" % tag] = r["should_not_merge"]["refused_wrong_merge_rule_2"]
            n["rule2c_identity_%s_refusals_naming_rule2c" % tag] = r["should_not_merge"]["refusals_that_name_rule_2c"]
            n["rule2c_identity_%s_refusals_left_by_user_authority" % tag] = r["should_not_merge"]["refusals_left_by_the_user_authority"]
            for g, v in r["groups"].items():
                n["rule2c_identity_%s_group_%s_n" % (tag, g)] = v["n"]
                n["rule2c_identity_%s_group_%s_wrong_splits" % (tag, g)] = v["wrong_split"]
                n["rule2c_identity_%s_group_%s_wrong_merges" % (tag, g)] = v["wrong_merge"]
            for cat, v in r["per_category"].items():
                n["rule2c_identity_%s_%s_wrong" % (tag, cat)] = v["wrong_split"] + v["wrong_merge"]
        c = ident["categories_of_identity_json_with_window_on"]
        n.update(rule2c_identity_v2_categories_wrong_splits_off=c["wrong_splits_off"], rule2c_identity_v2_categories_wrong_splits_on=c["wrong_splits_on"],
                 rule2c_identity_v2_categories_wrong_merges_off=c["wrong_merges_off"], rule2c_identity_v2_categories_wrong_merges_on=c["wrong_merges_on"],
                 rule2c_identity_v2_categories_changed=len(c["categories_changed"]))
    if tests:
        n.update(rule2c_tests_run=tests["ran"], rule2c_tests_ok=tests["ok"], rule2c_tests_new=tests["new_tests"],
                 rule2c_tests_old_files_unchanged_ok=tests["old_files_same_count_and_ok"])
    if reruns:
        n["rule2c_off_identity_json_byte_identical"] = reruns.get("identity_json_regenerated_byte_identical")
        if "mutants_rerun" in reruns:
            n["rule2c_off_mutants_compared"] = reruns["mutants_rerun"]["mutants_compared"]
            n["rule2c_off_mutants_identical_counts"] = reruns["mutants_rerun"]["identical_counts"]
        if "e0_rerun" in reruns:
            n["rule2c_off_e0_rerun_identical_totals"] = reruns["e0_rerun"]["identical"]
            n["rule2c_off_e0_rerun_kill_trials"] = reruns["e0_rerun"]["new"]["kill_trials"]
            n["rule2c_off_e0_rerun_kill_trials_with_violation"] = reruns["e0_rerun"]["new"]["kill_trials_with_violation"]
    return n


def section() -> str:
    e0, ident, tests, reruns = _load("e0_rule2c.json"), _load("identity_rule2c.json"), _load("tests_rule2c.json"), _load("rule2c_reruns.json")
    if not (e0 and ident):
        return ""
    t = e0["totals"]
    L = ["", "## 6. Identity rule 2c: an identical proposal shortly after a confirmation (added 26 November 2026)", "",
         "Written by `rule2c_results.py` (called from `make_results.py`) from `results/e0_rule2c.json`, `results/identity_rule2c.json`,",
         "`results/tests_rule2c.json` and `results/rule2c_reruns.json`. Definition and API: `API.md`, \"Identity rule 2c\".", "",
         "Why: on the device, a restarted LLM agent under a new task key repeated a send that the recovery had already confirmed",
         "(`agent/AGENT.md`, result 3). Rule 2 links a proposal only to effects that are not final, so it could not act.", "",
         "The option is off by default. With `Gateway(rule2_confirmed_window_s=W)` a proposal under another task key whose app,",
         "account, operation and normalised arguments equal those of an effect that was dispatched and became `CONFIRMED` at most",
         "W seconds ago (store clock, time of the commit of the transition) is `suspected_same`: no permit, the existing handle is",
         "returned, `Proposal.blocker_confirmed_recently` holds the age, and only `authorize_distinct` (the `user` authority) makes",
         "it an effect of its own. Nothing is written except the proposal row; no new state, transition or table.", "",
         "### With the option off, earlier results are unchanged", ""]
    if tests:
        L.append("- Unit tests: %d run, %s (%d recorded before in `tests.json`, %d new in `tests/%s`); the earlier test files give the "
                 "same counts and pass: %s. `tests.json` itself was not regenerated, so its keys keep their values."
                 % (tests["ran"], "all pass" if tests["ok"] else "FAILURES", tests["recorded_before_in_tests_json"], tests["new_tests"],
                    tests["new_file"], "yes" if tests["old_files_same_count_and_ok"] else "NO"))
    if reruns:
        L.append("- `identity_eval.py` rerun with the new code: `results/identity.json` regenerated byte for byte: %s."
                 % ("yes" if reruns.get("identity_json_regenerated_byte_identical") else "NO"))
        if "mutants_rerun" in reruns:
            m = reruns["mutants_rerun"]
            L.append("- Mutant audit rerun with the new code (`results/mutants_rerun_with_rule2c_code.json`): %d mutants compared with "
                     "`mutants.json` on trials, executed, flagged, missed and aborted, plus the totals (executed %s, flagged %s, missed %s) "
                     "and the unmutated control (%s trials, %s flagged): %s."
                     % (m["mutants_compared"], m["totals_new"]["executed"], m["totals_new"]["flagged"], m["totals_new"]["missed"],
                        m["control_new"]["trials"], m["control_new"]["flagged"],
                        "identical" if m["identical_counts"] else "DIFFERENT for " + ", ".join(m["differing"])))
        else:
            L.append("- Mutant audit rerun: not finished when this was written.")
        if "e0_rerun" in reruns:
            e = reruns["e0_rerun"]
            L.append("- Full E0 enumeration rerun with the new code and the recorded arguments (`results/e0_rerun_with_rule2c_code.json`): "
                     "%s kill trials (%s at hooks in process, %s at hooks by SIGKILL, %s random-time SIGKILLs landed), %s with a violation, at most "
                     "%s tap on a permit; %s no-kill controls, %s with a violation. Recorded in `e0.json`: %s kill trials (%s, %s, %s), %s with a "
                     "violation; %s controls. The at-hook trial counts, the violations per invariant, the taps per permit and the controls are %s; "
                     "the number of random-time kills that land depends on timing and is not compared."
                     % (e["new"]["kill_trials"], e["new"]["kill_trials_by_kind"]["at_hooks_in_process"], e["new"]["kill_trials_by_kind"]["at_hooks_sigkill"],
                        e["new"]["kill_trials_by_kind"]["random_time_sigkill"], e["new"]["kill_trials_with_violation"], e["new"]["max_taps_per_permit"],
                        e["new"]["control_trials"], e["new"]["control_trials_with_violation"], e["old"]["kill_trials"],
                        e["old"]["kill_trials_by_kind"]["at_hooks_in_process"], e["old"]["kill_trials_by_kind"]["at_hooks_sigkill"],
                        e["old"]["kill_trials_by_kind"]["random_time_sigkill"], e["old"]["kill_trials_with_violation"], e["old"]["control_trials"],
                        "identical" if e["identical"] else "NOT identical"))
            d = reruns.get("e0_rerun_default_arguments")
            if d:
                L.append("- A first rerun was started by mistake with the script's default arguments (fewer sampled double kills and chains): "
                         "%s kill trials, %s with a violation (`results/e0_rerun_default_args_with_rule2c_code.json`)."
                         % (d["kill_trials"], d["kill_trials_with_violation"]))
        else:
            L.append("- The full E0 enumeration of Section 1 was not rerun with the new code.")
    L += ["", "### Crash points on the new path (`e0_rule2c.py`, simulated app)", "",
          "Workload: propose, dispatch and confirm; an identical proposal under a second key (refused by rule 2c); the caller",
          "dispatches the returned handle anyway (refused); variant `user_separates`: `authorize_distinct`, dispatch, confirm, and a",
          "third identical proposal under a third key (refused again). After a kill the same workload runs again on the reopened",
          "store. Kill points: every firing of every crash hook during the workload, and five harness points where no hook fires",
          "(before and after the refused proposal, after the refused dispatch, after the separation, after the third proposal);",
          "each once as an in-process crash and once as a real SIGKILL of a child process. Window %g s." % e0["window_s"], "",
          "| | Trials | Kill reached | Trials with an invariant violation | Max taps on one permit | Refused handle dispatched | Third proposal made an effect | More instances than wanted |",
          "|---|---:|---:|---:|---:|---:|---:|---:|"]
    rows = [("All kills", t), ("in-process", e0["by_mode"]["raise"]), ("SIGKILL", e0["by_mode"]["sigkill"]),
            ("around the refusal (3 harness points)", e0["around_the_refusal"]),
            ("around the user separation", e0["around_the_user_separation"]), ("no kill (controls)", e0["controls_no_kill"])]
    for name, v in rows:
        L.append("| %s | %d | %d | %d | %d | %d | %d | %d |" % (name, v["trials"], v["kills_reached"], v["trials_with_violation"],
                 v["max_taps_per_permit"], v["refused_handle_dispatched"], v["third_proposal_created_effect"], v["dup"]))
    L += ["", "Violations by check, all kills: " + ", ".join("%s %d" % (c, t["violations"][c]) for c in CHECKS) + ". "
          "Hooks that never fire on this path (scheduler and expiry): %s." % ", ".join("`%s`" % h for h in e0["hooks_never_fired"]), "",
          "Against the world's truth (losses, not invariants). \"Wanted\" is one instance when the proposal stays refused and two",
          "when the user separates the pair.", "",
          "| World | Variant | Kill trials | Fewer instances than wanted | of which every effect is `CONFIRMED` | of which the first effect was left open |",
          "|---|---|---:|---:|---:|---:|"]
    for key, v in e0["by_world_and_variant"].items():
        w, var = key.split("|")
        L.append("| %s | %s | %d | %d | %d | %d |" % (w, var, v["trials"], v["missing"], v["confirmed_but_missing"], v["missing_and_first_effect_left_open"]))
    L += ["", "**Finding against the design.** After the user separates two identical effects, the second one can be reported",
          "`CONFIRMED` without an instance of its own: the policy's reading asks whether the content is present, and the first copy",
          "answers. This happened in %d of %d kill trials of `user_separates` (all of world `not_applied`, where the second effect's"
          % (e0["by_variant"]["user_separates"]["confirmed_but_missing"], e0["by_variant"]["user_separates"]["trials"]),
          "first tap is not applied, the no-kill control included, and the kills between the second effect's permit commit and its tap",
          "in the other worlds). It is the limit already recorded for rule-2 splits (two identical wanted effects are confused",
          "after a split); rule 2c makes such splits more frequent, because every wanted repeat inside the window needs one.", "",
          "### Identity errors with the option off and on (`identity_eval.py --rule2c`)", "",
          "%d synthetic proposals per category, a separate random stream; the base effect is dispatched and confirmed, then the"
          % ident["n_per_category"],
          "second proposal arrives at a random age inside the window (0 to %g s) or after it (up to ten windows). Default normaliser." % ident["window_s"], "",
          "| Category | Truth | n | Off: new / refused / same effect | Off: wrong | On: new / refused / same effect | On: wrong | On: refusals that name rule 2c | On: left by the user authority |",
          "|---|---|---:|---|---:|---|---:|---:|---:|"]
    off, on = ident["arms"]["rules1+2_window_off"]["per_category"], ident["arms"]["rules1+2+2c_window_on"]["per_category"]
    for cat in ident["categories"]:
        a, b = off[cat], on[cat]
        L.append("| `%s` | %s | %d | %d / %d / %d | %d | %d / %d / %d | %d | %d | %d |" % (
            cat, "replan" if a["truth"] == "merge" else "distinct", a["n"], a["new"], a["suspected_same"], a["same_effect"],
            a["wrong_split"] + a["wrong_merge"], b["new"], b["suspected_same"], b["same_effect"], b["wrong_split"] + b["wrong_merge"],
            b["refusal_names_2c"], b["user_exit_ok"]))
    ro, rn = ident["arms"]["rules1+2_window_off"], ident["arms"]["rules1+2+2c_window_on"]
    c = ident["categories_of_identity_json_with_window_on"]
    L += ["", "Totals: wrong splits %d of %d (off) and %d of %d (on); wrong merges %d of %d (off) and %d of %d (on), of the latter %d "
          "refused visibly and %d silent." % (ro["should_merge"]["wrong_split"], ro["should_merge"]["n"], rn["should_merge"]["wrong_split"],
                                              rn["should_merge"]["n"], ro["should_not_merge"]["wrong_merge"], ro["should_not_merge"]["n"],
                                              rn["should_not_merge"]["wrong_merge"], rn["should_not_merge"]["n"],
                                              rn["should_not_merge"]["refused_wrong_merge_rule_2"], rn["should_not_merge"]["silent_wrong_merge_rule_1"]),
          "", "- (a) A replan under a new key inside the window is caught when its normalised arguments are equal: %d of %d wrong splits remain, "
          "all from rewordings the default normaliser does not equate (paraphrases, and punctuation edits such as a hyphen for a space)."
          % (rn["groups"]["a"]["wrong_split"], rn["groups"]["a"]["n"]),
          "- (b) After the window the rule does nothing: a replan under a new key is a new effect again (%d of %d under a new key; a replan "
          "under the same key is still rule 1)." % (on["b_replan_new_key_identical_after_window"]["wrong_split"], on["b_replan_new_key_identical_after_window"]["n"]),
          "- (c) **The cost.** A distinct, wanted repeat inside the window is refused by construction: %d of %d (0 with the option off). "
          "Every one of these refusals is visible (`suspected_same`, not dispatchable, reason `suspected_same_effect_confirmed_recently`, "
          "%d of %d) and none is silent; the user authority ended %d of %d. After the window the repeat goes through (%d of %d wrong)."
          % (on["c_distinct_wanted_repeat_identical_inside_window"]["wrong_merge"] + on["c_distinct_wanted_repeat_reformatted_inside_window"]["wrong_merge"],
             on["c_distinct_wanted_repeat_identical_inside_window"]["n"] + on["c_distinct_wanted_repeat_reformatted_inside_window"]["n"],
             rn["should_not_merge"]["refusals_that_name_rule_2c"], rn["should_not_merge"]["refused_wrong_merge_rule_2"],
             rn["should_not_merge"]["refusals_left_by_the_user_authority"], rn["should_not_merge"]["refused_wrong_merge_rule_2"],
             on["c_distinct_wanted_repeat_identical_after_window"]["wrong_merge"], on["c_distinct_wanted_repeat_identical_after_window"]["n"]),
          "- (d) Distinct effects with different arguments are not touched: %d of %d wrong." % (rn["groups"]["d"]["wrong_merge"], rn["groups"]["d"]["n"]),
          "- On the 23 categories of `identity.json` (second proposal right after the confirmation), turning the option on changes %d "
          "categories (%s): wrong splits %d to %d, wrong merges %d to %d. The rule moves errors from silent duplicates to visible refusals; "
          "it does not remove them." % (len(c["categories_changed"]), ", ".join("`%s`" % x for x in c["categories_changed"]),
                                         c["wrong_splits_off"], c["wrong_splits_on"], c["wrong_merges_off"], c["wrong_merges_on"]),
          "", "### What this does not show", "",
          "- The window is a guess about how soon a replan follows a confirmation; nothing here measures real agents' delays or how often",
          "  users want an identical repeat within ten minutes. Both error counts above are by construction of the generator.",
          "- A replan that arrives after the window, or with reworded arguments, is still a duplicate.",
          "- The refusal needs someone to answer it. No user was in any of these runs; `authorize_distinct` was called by the test harness.",
          "- Simulated app only in this section; the device measurement is `agent/AGENT-fresh2.md`.", ""]
    return "\n".join(L)


def extend(text: str, summary: dict):
    extra = numbers()
    clash = set(extra) & set(summary)
    if clash:
        raise RuntimeError("rule2c keys clash with existing summary keys: %s" % sorted(clash))
    sec = section()
    return (text if not sec else text.rstrip("\n") + "\n" + sec), dict(summary, **extra)


if __name__ == "__main__":
    if "--run-tests" in sys.argv:
        print(json.dumps({k: v for k, v in run_tests().items() if k != "tests_per_file"}, indent=1))
    if "--compare" in sys.argv:
        print(json.dumps(compare_reruns(), indent=1, default=str)[:3000])
    print(json.dumps(numbers(), indent=1, sort_keys=True))
