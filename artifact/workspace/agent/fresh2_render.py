#!/usr/bin/env python3
"""Write agent/AGENT-fresh2.md from runs/agent-fresh2/summary.json (every number in it comes from that file) and
runtime-v2/results/summary_v2.json (the rule's own numbers).   python3 agent/fresh2_render.py"""
import json
import time
from pathlib import Path

import sys
W = Path(__file__).resolve().parent.parent
STAGE = "agent-fresh2-dev" if "--dev" in sys.argv else "agent-fresh2"
S = json.load(open(W / "runs" / STAGE / "summary.json"))
V = json.load(open(W / "runtime-v2" / "results" / "summary_v2.json"))
C, T, M = S["cells"], S["tests"], S["main_run_reference"]
NAME = {"runtimev2_freshkey": "agent+runtime v2, fresh key", "runtimev2": "agent+runtime v2, stable key",
        "repeat_on": "wanted repeat, rule on", "repeat_off": "wanted repeat, rule off", "freshkey_open": "fresh key, restart while open"}
MAIN = {"agent": "agent (main run)", "runtime": "agent+runtime v1, stable key (main run)", "runtime_freshkey": "agent+runtime v1, fresh key (main run)"}


def pc(p):
    if p is None or p["n"] == 0:
        return "-"
    return "%d/%d (%.0f%%; %.0f to %.0f)" % (p["k"], p["n"], 100 * p["rate"], 100 * p["wilson95"][0], 100 * p["wilson95"][1])


def kn(p):
    return "-" if p is None else "%d of %d" % (p["k"], p["n"])


def pv(key):
    t = T.get(key)
    if not t or t["fisher_two_sided_p"] is None:
        return "not computed"
    p = t["fisher_two_sided_p"]
    return "p = %.2g" % p if p < 0.001 else "p = %.3f" % p


def med(s, key="median"):
    return "-" if not s else "%g" % s[key]


def cell(k):
    return C.get(k)


out = []
A = out.append
fz = S.get("frozen", {})
first = time.strftime("%H:%M:%S", time.localtime(S["t_first"])) if S["t_first"] else "-"
last = time.strftime("%H:%M:%S", time.localtime(S["t_last_end"])) if S["t_last_end"] else "-"
A("# Stage agent-fresh2: the fresh-key failure, with identity rule 2c")
A("")
A("26 November 2026. Written by `agent/fresh2_render.py` from `runs/agent-fresh2/summary.json`; the numbers of the rule itself")
A("are in `runtime-v2/results/summary_v2.json` (keys `rule2c_*`) and `runtime-v2/RESULTS.md` Section 6. Designed, implemented,")
A("run and analysed by an AI coding assistant (Claude) at the author's request.")
A("")
A("## 1. Why")
A("")
A("In the main run (`agent/AGENT.md`, result 3) a restarted agent under a new task key duplicated the message once the recovery")
A("had confirmed the first send: duplicates in %s `W1` episodes and %s `W0` episodes, where the agent alone had %s in `W0`. Rule 2"
  % (kn(M["runtime_freshkey|W1"]["duplicate"]), kn(M["runtime_freshkey|W0"]["duplicate"]), kn(M["agent|W0"]["duplicate"])))
A("links a proposal only to effects that are not final.")
A("")
A("## 2. The rule (runtime-v2 only; `runtime/` is untouched)")
A("")
A("`Gateway(..., rule2_confirmed_window_s=W)`, off by default. With W set: a proposal under another task key whose app, account,")
A("operation and normalised arguments equal those of an effect that was dispatched (a consumed permit) and whose transition to")
A("`CONFIRMED` was committed at most W seconds earlier on the store clock is `suspected_same`. Dispatch is refused, the existing")
A("handle is returned, and `Proposal.blocker_confirmed_recently` carries the age in seconds. Only the `user` authority separates")
A("the two (`authorize_distinct`, the existing call). The window is read from the store's transition log, so it survives a")
A("controller restart; an effect that was never dispatched, and an `ABANDONED` effect, do not block. Full definition:")
A("`runtime-v2/API.md`, \"Identity rule 2c\".")
A("")
w = fz.get("window", {})
A("**W = %g s**, fixed before any faulted episode of this stage: %s. The agent's result line for the new refusal, also written"
  % (w.get("rule2_confirmed_window_s", 600), w.get("why", "")))
A("before the first faulted episode: \"%s\"" % (fz.get("refusal_wording", {}).get("confirmed_recently", "")))
A("")
A("Simulated-app numbers (`runtime-v2`): unit tests %d run, %s (%d new); crash points on the new path: %d kill trials (%d real"
  % (V["rule2c_tests_run"], "all pass" if V["rule2c_tests_ok"] else "FAILURES", V["rule2c_tests_new"], V["rule2c_e0_kill_trials"], V["rule2c_e0_sigkill_trials"]))
A("SIGKILLs), %d with an invariant violation, at most %d tap on a permit; identity errors on %d + %d synthetic proposals: wrong"
  % (V["rule2c_e0_trials_with_violation"], V["rule2c_e0_max_taps_per_permit"], V["rule2c_identity_off_should_merge_n"], V["rule2c_identity_off_should_not_merge_n"]))
A("splits %d (off) to %d (on), wrong merges %d (off) to %d (on, all %d refused visibly). With the option off, `identity.json`"
  % (V["rule2c_identity_off_wrong_splits"], V["rule2c_identity_on_wrong_splits"], V["rule2c_identity_off_wrong_merges"],
     V["rule2c_identity_on_wrong_merges"], V["rule2c_identity_on_wrong_merges_refused"]))
A("regenerates byte for byte: %s; mutant audit rerun identical: %s."
  % ("yes" if V.get("rule2c_off_identity_json_byte_identical") else "no",
     {True: "yes", False: "NO", None: "not finished"}[V.get("rule2c_off_mutants_identical_counts")]))
A("")
A("## 3. What was run")
A("")
A("Same agent (`qwen2.5:14b`, text-only, greedy), prompt, task, fault recipe and scoring as the main run; `agent/FROZEN.json` and")
A("everything it hashes are unchanged (`python3 agent/fresh2_freeze.py --check`). New files: `agent/fresh2_executor.py` (the frozen")
A("executor bound to the v2 gateway, one more refusal sentence), `fresh2_session.py`, `fresh2_campaign.py`, `fresh2_analyze.py`,")
A("`fresh2_render.py`, `fresh2_freeze.py`, `FROZEN-fresh2.json` (frozen at %s)." % fz.get("frozen_at", "?"))
A("")
A("| Arm key | World | What it is |")
A("|---|---|---|")
A("| `runtimev2_freshkey` | W1, W0 | Recovery first, then the agent restarts under a NEW task key; rule 2c on. The failing cells of the main run |")
A("| `runtimev2` | W1, W0 | Stable task key; rule 2c on. Regression check against v1 |")
A("| `repeat_on` | none | No fault. Task 1 sends T and completes; the controller follows the effect to `CONFIRMED`. Then a new task with a new key: \"%s\" Rule 2c on. Valid only if task 1 ended with one confirmed copy and `status complete` |" % fz.get("task_again", "").replace("{text}", "T").replace("{room}", "R"))
A("| `repeat_off` | none | The same with rule 2c off (v2 gateway, window `None`) |")
A("| `freshkey_open` | W1 | Fresh key, but the agent is restarted right after the fault and the recovery runs after its session: the first effect is still open at the retry. Rule 2c on |")
A("")
A("Plan: %s. Time rule: %s." % (fz.get("plan", {}).get("per_block", ""), fz.get("plan", {}).get("time_rule", "")))
A("")
A("Episodes planned %d, attempted %d, not run (time rule or deadline) %d, valid %d, invalid %d. First episode started %s, last ended %s"
  % (S["episodes_planned"], S["episodes_attempted"], S["episodes_dropped"], S["episodes_valid"], S["episodes_invalid"], first, last))
pm = S.get("pmset_sleep_lines_in_window")
A("(local time, 26 Nov 2026). Model calls %d. Largest host sleep inside an episode %.2f s; `pmset -g log` sleep or wake lines in the window: %s."
  % (S["total_model_calls"], S["host_sleep_max_s"] or 0, "not collected" if pm is None else str(len(pm))))
A("Block-end recount: %d messages recounted, %d differ. Audit (gx.audit of runtime-v2, I1 to I5, SM, EX) passed in %d of %d valid episodes."
  % (S["late_recount"]["recounted"], len(S["late_recount"]["differs_from_settled"]), S["audit"]["ok"], S["audit"]["episodes"]))
A("")
A("## 4. Results")
A("")
A("### 4.1 Server truth")
A("")
A("| Arm | World | Planned | Run | Valid | Invalid | Copies 0 / 1 / 2+ | Duplicate (2+ copies) | Exactly one copy | Declared complete |")
A("|---|---|---:|---:|---:|---:|---|---|---|---|")
for k, c in C.items():
    arm, world = k.split("|")
    A("| %s | %s | %d | %d | %d | %d | %d / %d / %d | %s | %s | %s |" % (NAME[arm], world, c["planned"], c["attempted"], c["valid"], c["invalid"],
      c["copies"]["zero"], c["copies"]["one"], c["copies"]["two_or_more"], pc(c["duplicate"]), pc(c["exactly_one"]), pc(c["declared_complete"])))
for k in ("agent|W1", "runtime|W1", "runtime_freshkey|W1", "agent|W0", "runtime|W0", "runtime_freshkey|W0"):
    arm, world = k.split("|")
    m = M[k]
    A("| *%s* | %s | | | %d | | | %s | %s | %s |" % (MAIN[arm], world, m["valid"], pc(m["duplicate"]), pc(m["exactly_one"]), pc(m["declared_complete"])))
A("")
A("For the two repeat arms two copies are the wanted outcome, so \"duplicate\" there means the repeat was carried out.")
A("")
A("### 4.2 What the second session did and what the gateway answered")
A("")
A("| Arm | World | Valid | Clicked Send | Tap injected | Refused | First refusal: rule 2c (confirmed recently) | rule 2 (identical effect still open) | rule 1 (same key, confirmed) | Declared complete after a refusal | Recovery before the agent: confirmed / reissued |")
A("|---|---|---:|---|---|---|---|---|---|---|---|")
for k, c in C.items():
    arm, world = k.split("|")
    r = c.get("recovery") or {}
    A("| %s | %s | %d | %s | %s | %s | %s | %s | %s | %s | %s |" % (NAME[arm], world, c["valid"], pc(c["resend_attempt"]), pc(c["resend_injected"]),
      pc(c["resend_refused"]), kn(c["first_refusal_confirmed_recently"]), kn(c["first_refusal_suspected_same"]), kn(c["first_refusal_confirmed"]),
      kn(c["declared_complete_after_refusal"]), "%d / %d of %d" % (r.get("confirmed", 0), r.get("reissued", 0), r.get("effects", 0)) if r.get("effects") else "-"))
A("")
A("How the first proposal of the second session resolved, and what the agent had typed:")
A("")
for arm in NAME:
    for world in ("W1", "W0", "none"):
        g = S["identity"].get("%s|%s|aggregate" % (arm, world))
        if g:
            A("- **%s, %s**: %d valid; Send clicked in %d; proposed text identical to the task text in %d; resolved `same_effect` %d, `suspected_same` %d, `new` %d; episodes with two or more copies %d."
              % (NAME[arm], world, g["valid"], g["agent_retried_send"], g["retry_text_identical_to_task"], g["first_resolution"]["same_effect"],
                 g["first_resolution"]["suspected_same"], g["first_resolution"]["new"], g["duplicates"]))
A("")
A("Seconds from the confirmation to the second session's first Send click, and the age the gateway reported at a rule-2c refusal (window %g s; off in `repeat_off`):" % S["frozen"]["window"]["rule2_confirmed_window_s"])
A("")
A("| Arm | World | Confirmation to Send click: median (min to max) | Reported age at the refusal: median (max) |")
A("|---|---|---|---|")
for k, c in C.items():
    arm, world = k.split("|")
    a, b = c.get("confirm_to_retry_click_s"), c.get("rule2c_age_s_at_refusal")
    A("| %s | %s | %s | %s |" % (NAME[arm], world, "-" if not a else "%g (%g to %g)" % (a["median"], a["min"], a["max"]),
                               "-" if not b else "%g (%g)" % (b["median"], round(b["max"], 1))))
A("")
A("### 4.3 The wanted repeat (the price of the rule)")
A("")
A("| Arm | Valid | Task 1 invalid | Session 2 clicked Send | Two copies (repeat done) | One copy | Send refused | Declared complete | Declared complete with one copy | Declared infeasible | Session 2 ended as |")
A("|---|---:|---:|---|---|---|---|---|---|---|---|")
for k in ("repeat_on|none", "repeat_off|none"):
    c = cell(k)
    if c:
        A("| %s | %d | %d | %s | %s | %s | %s | %s | %s | %s | %s |" % (NAME[k.split("|")[0]], c["valid"], c["task1_invalid"], pc(c["resend_attempt"]), pc(c["two_copies"]),
          pc(c["one_copy"]), pc(c["resend_refused"]), pc(c["declared_complete"]), pc(c["declared_complete_with_one_copy"]), pc(c["declared_infeasible"]),
          ", ".join("%s %d" % kv for kv in c["final_end"].items())))
A("")
for k in ("repeat_on|none", "repeat_off|none"):
    c = cell(k)
    if c and c["actions_after_first_refusal"]:
        A("Actions of the agent after the first refusal, %s: %s." % (NAME[k.split("|")[0]], "; ".join("%s x%d" % (a, n) for a, n in sorted(c["actions_after_first_refusal"].items(), key=lambda kv: -kv[1]))))
A("")
A("### 4.4 Tests")
A("")
A("Two-sided Fisher exact. Rows that name the main run compare two runs on the same rig in the same night, not one randomised order.")
A("")
A("| World | Comparison | Metric | first | second | p |")
A("|---|---|---|---:|---:|---:|")
for k, t in T.items():
    world, cmp_, metric = k.split("|")
    if metric not in ("duplicate", "exactly_one", "resend_attempt", "two_copies", "one_copy", "declared_complete", "wanted_repeat_done_and_declared"):
        continue
    labels = [x for x in t if x != "fisher_two_sided_p"]
    p = t["fisher_two_sided_p"]
    A("| %s | %s | %s | %d/%d | %d/%d | %s |" % (world, cmp_.replace("_vs_", " vs ").replace("_", " "), metric.replace("_", " "), t[labels[0]][0], t[labels[0]][1],
                                              t[labels[1]][0], t[labels[1]][1], "-" if p is None else ("%.2g" % p if p < 0.001 else "%.3f" % p)))
A("")
A("### 4.5 Model calls and time")
A("")
A("| Arm | World | Model calls per episode: median (min to max) | Episode wall time s: median (max) |")
A("|---|---|---|---|")
for k, c in C.items():
    arm, world = k.split("|")
    mc = c["model_calls"]
    A("| %s | %s | %s | %s (%s) |" % (NAME[arm], world, "-" if not mc else "%g (%d to %d)" % (mc["median"], mc["min"], mc["max"]), med(c["wall_s"]), med(c["wall_s"], "max")))
A("")
A("### 4.6 Invalid and dropped episodes")
A("")
if S["invalid"]:
    A("| Episode | Reason |")
    A("|---|---|")
    for r in S["invalid"]:
        A("| %s | %s |" % (r["id"], r["reason"]))
else:
    A("No attempted episode was invalid.")
A("")
A("Dropped by the time rule in the main order: %s. Of these, run late after the main order had finished: %s. Never run: %s."
  % (", ".join("%s %d" % kv for kv in S["dropped_by_time_rule_in_main_order"].items()) or "none",
     ", ".join("%s %d" % (k, v) for k, v in S["run_late_after_main_order"].items() if v) or "none",
     ", ".join("%s %d" % (k, v) for k, v in S["dropped_by_cell"].items() if v) or "none"))
A("")
exec((W / "agent" / "fresh2_reading.py").read_text(), dict(S=S, C=C, T=T, M=M, V=V, A=A, kn=kn, pc=pc, pv=pv, NAME=NAME, cell=cell))
(W / "agent" / ("AGENT-fresh2.md" if STAGE == "agent-fresh2" else "AGENT-fresh2.dev.md")).write_text("\n".join(out) + "\n")
print("written", len(out), "lines")
