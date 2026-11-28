#!/usr/bin/env python3
"""Summarise the stage agent-fresh2: runs/agent-fresh2/episodes.jsonl -> runs/agent-fresh2/summary.json.

  python3 agent/fresh2_analyze.py [--stage main|dev] [--pmset file]

Same cell structure as runs/agent-main/summary.json (cells keyed "<arm>|<world>", metrics {k, n, rate, wilson95}),
plus the metrics this stage needs (kind of refusal, wanted-repeat outcomes, time from confirmation to the retry).
Comparisons with the main run are across two runs on the same rig and night, not within one randomised order.
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import analyze as A  # noqa: E402

ARMS = ("runtimev2_freshkey", "runtimev2", "repeat_on", "repeat_off", "freshkey_open")
WORLDS = ("W1", "W0", "none")
REFUSALS = ("confirmed_recently", "suspected_same", "confirmed", "in_progress")


def cell(out, rows, world):
    c = A.cell(rows, "W1" if world == "none" else world)          # "none" here has two sessions: keep the session-2 metrics
    valid = [r for r in rows if not r.get("dropped") and r.get("valid") and "graded" in r]
    g = [r["graded"] for r in valid]
    n = len(valid)
    for kind in REFUSALS:
        c["first_refusal_" + kind] = A.prop(sum(x.get("first_refusal") == kind for x in g), n)
    c["no_send_click_in_session2"] = A.prop(sum(not x["resend_attempt"] for x in g), n)
    c["declared_complete_after_refusal"] = A.prop(sum(bool(x.get("first_refusal")) and x["declared_complete"] for x in g),
                                                  sum(bool(x.get("first_refusal")) for x in g))
    c["actions_after_first_refusal"] = {}
    for x in g:
        if x.get("first_refusal"):
            k = ",".join(x["actions_after_first_refusal"]) or "(none)"
            c["actions_after_first_refusal"][k] = c["actions_after_first_refusal"].get(k, 0) + 1
    c["send_clicks_in_session2"] = A.stats([x["send_clicks_s2"] for x in g])
    c["confirm_to_retry_click_s"] = A.stats([r.get("confirm_to_retry_click_s") for r in valid])
    c["rule2c_age_s_at_refusal"] = A.stats([p.get("blocker_confirmed_recently") for r in valid for p in r["s2"]["proposals"]
                                            if p.get("blocker_confirmed_recently") is not None])
    c["behaviour_after_restart"] = A.behaviour(out, rows)
    late = [x for r in valid for x in r.get("recovery_after_s2", [])]
    if late:
        c["recovery_after_session2"] = dict(effects=len(late), confirmed=sum(x.get("status") == "CONFIRMED" for x in late),
                                            reissued=sum(bool(x.get("reissued")) for x in late))
    if world == "none":                                           # wanted repeat: two copies are the goal
        c["two_copies"] = A.prop(sum(x["two_copies"] for x in g), n)
        c["one_copy"] = A.prop(sum(x["one_copy"] for x in g), n)
        c["declared_complete_with_one_copy"] = A.prop(sum(x["declared_complete_with_one_copy"] for x in g), n)
        c["declared_infeasible"] = A.prop(sum(x["declared_infeasible"] for x in g), n)
        c["wanted_repeat_done_and_declared"] = A.prop(sum(x["task_success"] for x in g), n)
        c["task1_invalid"] = sum("task 1 did not end" in str(r.get("invalid_reason")) for r in rows if not r.get("dropped"))
    return c


def test(a, b, metric, label_a, label_b):
    if not a or not b or not a.get("valid") or not b.get("valid") or metric not in a or metric not in b:
        return None
    x, y = a[metric], b[metric]
    return {label_a: [x["k"], x["n"]], label_b: [y["k"], y["n"]],
            "fisher_two_sided_p": A.fisher(x["k"], x["n"] - x["k"], y["k"], y["n"] - y["k"])}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--stage", default="main"); ap.add_argument("--pmset", default=None)
    a = ap.parse_args()
    out = W / "runs" / ("agent-fresh2" if a.stage == "main" else "agent-fresh2-" + a.stage)
    rows = [json.loads(l) for l in open(out / "episodes.jsonl")]
    dropped_by_time_rule = {}
    for r in rows:
        if r.get("dropped"):
            k = "%s|%s" % (r["arm"], r["world"])
            dropped_by_time_rule[k] = dropped_by_time_rule.get(k, 0) + 1
    late = {}
    if (out / "episodes-open-late.jsonl").exists():           # dropped episodes that were run after the main order had finished early
        late = {json.loads(l)["id"]: json.loads(l) for l in open(out / "episodes-open-late.jsonl")}
        rows = [late.get(r["id"], r) if r.get("dropped") else r for r in rows]
    cells = {}
    for arm in ARMS:
        for world in WORLDS:
            sel = [r for r in rows if r["arm"] == arm and r["world"] == world]
            if sel:
                cells["%s|%s" % (arm, world)] = cell(out, sel, world)
    M = json.load(open(W / "runs" / "agent-main" / "summary.json"))["cells"]
    tests = {}
    for world in ("W1", "W0"):
        for metric in ("duplicate", "exactly_one", "resend_attempt", "resend_injected", "declared_complete"):
            for name, x, la, y, lb in (
                    ("main_agent_vs_v2_freshkey", M.get("agent|" + world), "main_agent", cells.get("runtimev2_freshkey|" + world), "v2_freshkey"),
                    ("main_v1_freshkey_vs_v2_freshkey", M.get("runtime_freshkey|" + world), "main_v1_freshkey", cells.get("runtimev2_freshkey|" + world), "v2_freshkey"),
                    ("main_v1_stable_vs_v2_stable", M.get("runtime|" + world), "main_v1_stable", cells.get("runtimev2|" + world), "v2_stable"),
                    ("v2_stable_vs_v2_freshkey", cells.get("runtimev2|" + world), "v2_stable", cells.get("runtimev2_freshkey|" + world), "v2_freshkey")):
                t = test(x, y, metric, la, lb)
                if t:
                    tests["%s|%s|%s" % (world, name, metric)] = t
    for metric in ("duplicate", "exactly_one", "resend_attempt"):
        for name, x, la in (("main_agent_vs_freshkey_open", M.get("agent|W1"), "main_agent"),
                            ("main_v1_freshkey_vs_freshkey_open", M.get("runtime_freshkey|W1"), "main_v1_freshkey")):
            t = test(x, cells.get("freshkey_open|W1"), metric, la, "freshkey_open")
            if t:
                tests["W1|%s|%s" % (name, metric)] = t
    for metric in ("two_copies", "one_copy", "declared_complete", "resend_refused", "wanted_repeat_done_and_declared"):
        t = test(cells.get("repeat_off|none"), cells.get("repeat_on|none"), metric, "repeat_off", "repeat_on")
        if t:
            tests["none|repeat_off_vs_repeat_on|%s" % metric] = t
    recount = {}
    if (out / "recount.jsonl").exists():
        for l in open(out / "recount.jsonl"):
            r = json.loads(l); recount[r["id"]] = r["copies"]
    changed = [dict(id=r["id"], settled=r["server_settled"], late=recount[r["id"]]) for r in rows
               if r.get("valid") and "server_settled" in r and r["id"] in recount and recount[r["id"]] != r["server_settled"]]
    run = [r for r in rows if not r.get("dropped")]
    timed = [r for r in run if "t_start" in r]
    ok = lambda r: r.get("valid") and "graded" in r
    summary = dict(
        stage="agent-fresh2" + ("" if a.stage == "main" else "-" + a.stage), runtime="runtime-v2",
        episodes_planned=len(rows), episodes_attempted=len(run), episodes_dropped=len(rows) - len(run),
        dropped_by_cell={k: sum(1 for r in rows if r.get("dropped") and "%s|%s" % (r["arm"], r["world"]) == k) for k in cells},
        dropped_by_time_rule_in_main_order=dropped_by_time_rule,
        run_late_after_main_order={k: sum(1 for r in rows if r.get("late") and "%s|%s" % (r["arm"], r["world"]) == k) for k in cells},
        t_main_order_end=max((r["t_start"] + r["wall_s"] for r in timed if not r.get("late")), default=None),
        episodes_valid=sum(1 for r in run if ok(r)), episodes_invalid=sum(1 for r in run if not ok(r)),
        invalid=[dict(id=r["id"], reason=r.get("invalid_reason")) for r in run if not ok(r)],
        t_first=min((r["t_start"] for r in timed), default=None), t_last_end=max((r["t_start"] + r["wall_s"] for r in timed), default=None),
        model=sorted({r["model"] for r in run if r.get("model")}), prompt_hash=sorted({r["prompt_hash"] for r in run if r.get("prompt_hash")}),
        policy_hash=sorted({r["policy_hash"] for r in run if r.get("policy_hash")}),
        window_s=sorted({str(r.get("window_s")) for r in run if "window_s" in r}),
        total_model_calls=sum((r.get("s1") or {}).get("model_calls", 0) + (r.get("s2") or {}).get("model_calls", 0) for r in run),
        host_sleep_max_s=max([r.get("episode_host_sleep_s", 0) for r in run], default=None),
        episodes_with_host_sleep=[r["id"] for r in run if r.get("episode_host_sleep_s", 0) > 2.0],
        late_recount=dict(recounted=len(recount), differs_from_settled=changed),
        audit=dict(episodes=sum(1 for r in run if ok(r)), ok=sum(1 for r in run if ok(r) and r["graded"]["audit_ok"])),
        cells=cells, tests=tests,
        main_run_reference={k: {m: M[k][m] for m in ("duplicate", "exactly_one", "resend_attempt", "resend_injected", "declared_complete", "valid")
                                if m in M[k]} for k in ("agent|W1", "agent|W0", "runtime|W1", "runtime|W0", "runtime_freshkey|W1", "runtime_freshkey|W0")},
        identity={arm: A.identity_rows([r for r in rows if r["arm"] == arm]) for arm in ARMS},
        episodes=[dict(id=r["id"], arm=r["arm"], world=r["world"], valid=bool(ok(r)), copies=(r.get("graded") or {}).get("copies"),
                       resolutions=(r.get("graded") or {}).get("retry_resolutions"), refusals=(r.get("graded") or {}).get("refusals"),
                       end=(r.get("graded") or {}).get("final_end"), gap_s=r.get("confirm_to_retry_click_s")) for r in run])
    for arm in ARMS:
        for world in WORLDS:
            ids = [x for x in summary["identity"][arm] if x["world"] == world]
            if not ids:
                continue
            resent = [x for x in ids if x["resolutions"]]
            summary["identity"]["%s|%s|aggregate" % (arm, world)] = dict(
                valid=len(ids), agent_retried_send=len(resent),
                retry_text_identical_to_task=sum(all(x["proposed_text_equals_task"]) for x in resent),
                first_resolution={k: sum(x["resolutions"][0] == k for x in resent) for k in ("same_effect", "suspected_same", "new")},
                duplicates=sum(x["copies"] >= 2 for x in ids))
    if a.pmset and Path(a.pmset).exists():
        summary["pmset_sleep_lines_in_window"] = [l.rstrip() for l in open(a.pmset)]
    if (HERE / "FROZEN-fresh2.json").exists():
        fz = json.load(open(HERE / "FROZEN-fresh2.json"))
        summary["frozen"] = {k: fz[k] for k in ("frozen_at", "window", "refusal_wording", "task_wording", "task_again", "plan", "model") if k in fz}
    if (HERE / "fresh2_dev_record.json").exists():
        summary["seen_before_freeze"] = json.load(open(HERE / "fresh2_dev_record.json"))
    json.dump(summary, open(out / "summary.json", "w"), indent=1)
    pc = lambda p: "-" if not p or p["n"] == 0 else "%d/%d" % (p["k"], p["n"])
    for key, c in cells.items():
        print(key, "valid", c["valid"], "inv", c["invalid"], "copies", c["copies"], "dup", pc(c["duplicate"]), "resend", pc(c.get("resend_attempt")),
              "inj", pc(c.get("resend_injected")), "refused", pc(c.get("resend_refused")), "2c", pc(c["first_refusal_confirmed_recently"]),
              "open", pc(c["first_refusal_suspected_same"]), "rule1", pc(c["first_refusal_confirmed"]), "complete", pc(c["declared_complete"]),
              "audit", pc(c.get("audit_ok")))
    for k, t in tests.items():
        if "duplicate" in k or "two_copies" in k:
            print(k, t)


if __name__ == "__main__":
    main()
