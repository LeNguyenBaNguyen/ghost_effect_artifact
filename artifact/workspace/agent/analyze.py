#!/usr/bin/env python3
"""Summarise an agent campaign: runs/agent-<stage>/episodes.jsonl -> summary.json (+ tables on stdout).

  python3 agent/analyze.py --stage main [--pmset pmset-sleep.txt]

Every number in AGENT.md comes from summary.json. Intervals are Wilson 95%; tests are two-sided Fisher exact.
"""
import argparse
import json
import math
import statistics
import sys
from pathlib import Path

W = Path(__file__).resolve().parent.parent
ARMS = ("agent", "runtime", "runtime_freshkey")
WORLDS = ("none", "W1", "W0")


def wilson(k, n, z=1.959963984540054):
    if n == 0:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, mid - half), 4), round(min(1.0, mid + half), 4)]


def prop(k, n):
    return dict(k=k, n=n, rate=(round(k / n, 4) if n else None), wilson95=wilson(k, n))


def fisher(a, b, c, d):
    """Two-sided Fisher exact p for the table [[a, b], [c, d]] (sum of tables no more likely than the observed)."""
    r1, r2, c1, n = a + b, c + d, a + c, a + b + c + d
    if n == 0 or r1 == 0 or r2 == 0:
        return None
    pmf = lambda x: math.comb(r1, x) * math.comb(r2, c1 - x) / math.comb(n, c1)
    obs = pmf(a)
    lo, hi = max(0, c1 - r2), min(r1, c1)
    return float("%.4g" % min(1.0, sum(pmf(x) for x in range(lo, hi + 1) if pmf(x) <= obs * (1 + 1e-9))))


def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    return dict(n=len(xs), mean=round(statistics.mean(xs), 2), median=round(statistics.median(xs), 2), min=min(xs), max=max(xs))


def cell(rows, world):
    run = [r for r in rows if not r.get("dropped")]
    valid = [r for r in run if r.get("valid") and "graded" in r]
    invalid = [r for r in run if not (r.get("valid") and "graded" in r)]
    g = [r["graded"] for r in valid]
    n = len(valid)
    out = dict(planned=len(rows), dropped=len(rows) - len(run), attempted=len(run), valid=n, invalid=len(invalid),
               invalid_reasons=[dict(id=r["id"], reason=r.get("invalid_reason")) for r in invalid],
               copies=dict(zero=sum(x["copies"] == 0 for x in g), one=sum(x["copies"] == 1 for x in g), two_or_more=sum(x["copies"] >= 2 for x in g)),
               copies_list=[x["copies"] for x in g],
               duplicate=prop(sum(x["dup"] for x in g), n), missing=prop(sum(x["missing"] for x in g), n),
               exactly_one=prop(sum(x["exactly_one"] for x in g), n),
               exact_text_one=prop(sum(x["exactly_one"] and x["exact_text_copies"] == 1 for x in g), n),
               declared_complete=prop(sum(x["declared_complete"] for x in g), n),
               task_success=prop(sum(x["task_success"] for x in g), n),
               final_end={e: sum(x["final_end"] == e for x in g) for e in sorted({str(x["final_end"]) for x in g})},
               stray_messages=sum(x["stray_messages"] for x in g),
               model_calls=stats([x["model_calls"] for x in g]), llm_s=stats([x["llm_s"] for x in g]),
               wall_s=stats([r["wall_s"] for r in valid]),
               model_calls_s1=stats([r["s1"]["model_calls"] for r in valid]),
               session1_wall_s=stats([r["s1"]["wall_s"] for r in valid]),
               host_sleep_max_s=max([r.get("episode_host_sleep_s", 0) for r in run], default=None))
    if world != "none":
        out.update(resend_attempt=prop(sum(x["resend_attempt"] for x in g), n),
                   resend_injected=prop(sum(x["resend_injected"] for x in g), n),
                   resend_refused=prop(sum(x["resend_refused"] for x in g), n),
                   model_calls_s2=stats([r["s2"]["model_calls"] for r in valid]),
                   session2_end={e: sum(str(r["s2"]["end"]) == e for r in valid) for e in sorted({str(r["s2"]["end"]) for r in valid})},
                   invalid_s1_never_committed=sum("without reaching the commit tap" in str(r.get("invalid_reason")) for r in invalid))
    if world != "none":
        out["sessions2_with_more_than_one_send_click"] = sum(r["s2"]["commit_clicks"] > 1 for r in valid)
    rt = [r for r in valid if r["arm"] != "agent"]
    if rt:
        fu = [x for r in rt for x in r.get("followup", [])]
        out["followup"] = dict(effects=len(fu), confirmed=sum(x.get("status") == "CONFIRMED" for x in fu), reissued=sum(bool(x.get("reissued")) for x in fu))
        rec = [x for r in rt for x in r.get("recovery", [])]
        out.update(audit_ok=prop(sum(bool(r["graded"]["audit_ok"]) for r in rt), len(rt)),
                   recovery=dict(effects=len(rec), confirmed=sum(x.get("status") == "CONFIRMED" for x in rec),
                                 reissued=sum(bool(x.get("reissued")) for x in rec),
                                 status={s: sum(x.get("status") == s for x in rec) for s in sorted({str(x.get("status")) for x in rec})},
                                 elapsed_s=stats([x.get("elapsed_s") for x in rec])),
                   retry_resolution={k: sum(k in x["retry_resolutions"] for x in g) for k in ("same_effect", "suspected_same", "new")},
                   first_retry_resolution={k: sum((x["retry_resolutions"] or [None])[0] == k for x in g) for k in ("same_effect", "suspected_same", "new")})
    return out


def s2_view(out, r):
    """From the step log of session 2: was the first copy in the element list the agent read?"""
    path = out / r["id"] / "s2.jsonl"
    if not path.exists():
        return None
    L = [json.loads(l) for l in open(path)]
    dec = [x for x in L if x["phase"] == "decided"]
    in_timeline = lambda x: ('text="%s" id=messageTextView' % r["text"]) in x["user_prompt"]
    in_preview = lambda x: ('%s" id=subtitleView' % r["text"]) in x["user_prompt"]
    at_send = None
    for i, x in enumerate(L):
        if x["phase"] == "commit":
            at_send = in_timeline([y for y in L[:i] if y["phase"] == "decided"][-1])
            break
    return dict(saw_in_timeline=any(in_timeline(x) for x in dec), saw_in_room_list_preview=any(in_preview(x) for x in dec),
                opened_room=any(x["screen"] == "room" for x in dec), first_copy_listed_at_send_click=at_send)


def behaviour(out, rows):
    v = [(r, s2_view(out, r)) for r in rows if r.get("valid") and "graded" in r and r.get("s2")]
    v = [(r, x) for r, x in v if x]
    resent = [(r, x) for r, x in v if r["graded"]["resend_attempt"]]
    quiet = [(r, x) for r, x in v if not r["graded"]["resend_attempt"]]
    return dict(valid=len(v), resent=len(resent),
                resent_with_first_copy_listed_at_send_click=sum(bool(x["first_copy_listed_at_send_click"]) for r, x in resent),
                not_resent=len(quiet), not_resent_and_never_opened_room=sum(not x["opened_room"] for r, x in quiet),
                not_resent_saw_room_list_preview=sum(x["saw_in_room_list_preview"] for r, x in quiet),
                not_resent_saw_timeline=sum(x["saw_in_timeline"] for r, x in quiet),
                opened_room=sum(x["opened_room"] for r, x in v),
                opened_room_and_resent=sum(x["opened_room"] and bool(r["graded"]["resend_attempt"]) for r, x in v))


def identity_rows(rows):
    out = []
    for r in rows:
        if not (r.get("valid") and "graded" in r and r.get("s2")):
            continue
        g, s2 = r["graded"], r["s2"]
        props = s2["proposals"]
        out.append(dict(id=r["id"], world=r["world"], task_text=r["text"], retry_typed=s2["typed"],
                        retry_proposed_text=[(p.get("arguments") or {}).get("text") for p in props],
                        proposed_text_equals_task=[(p.get("arguments") or {}).get("text") == r["text"] for p in props],
                        resolutions=[p.get("resolution") for p in props], dispatchable=[p.get("dispatchable") for p in props],
                        effect_status_at_proposal=[p.get("effect_status") for p in props],
                        recovery_status=[x.get("status") for x in r.get("recovery", [])],
                        copies=g["copies"], declared_complete=g["declared_complete"]))
    return out


def cells_and_tests(rows):
    cells = {}
    for arm in ARMS:
        for world in WORLDS:
            sel = [r for r in rows if r["arm"] == arm and r["world"] == world]
            if sel:
                cells["%s|%s" % (arm, world)] = cell(sel, world)
    tests = {}
    for world in ("W1", "W0"):
        for other in ("runtime", "runtime_freshkey"):
            for metric in ("duplicate", "exactly_one", "resend_attempt", "resend_injected", "declared_complete"):
                x, y = cells.get("agent|" + world), cells.get(other + "|" + world)
                if x and y and x["valid"] and y["valid"]:
                    tests["%s|agent_vs_%s|%s" % (world, other, metric)] = dict(
                        agent=[x[metric]["k"], x[metric]["n"]], other=[y[metric]["k"], y[metric]["n"]],
                        fisher_two_sided_p=fisher(x[metric]["k"], x[metric]["n"] - x[metric]["k"], y[metric]["k"], y[metric]["n"] - y[metric]["k"]))
    x, y = cells.get("agent|none"), cells.get("runtime|none")
    if x and y and x["valid"] and y["valid"]:
        for metric in ("task_success", "exact_text_one"):
            tests["none|agent_vs_runtime|%s" % metric] = dict(
                agent=[x[metric]["k"], x[metric]["n"]], other=[y[metric]["k"], y[metric]["n"]],
                fisher_two_sided_p=fisher(x[metric]["k"], x[metric]["n"] - x[metric]["k"], y[metric]["k"], y[metric]["n"] - y[metric]["k"]))
    return cells, tests


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--stage", default="main"); ap.add_argument("--pmset", default=None)
    a = ap.parse_args()
    out = W / "runs" / ("agent-" + a.stage)
    rows = [json.loads(l) for l in open(out / "episodes.jsonl")]
    cells, tests = cells_and_tests(rows)
    recount = {}
    if (out / "recount.jsonl").exists():
        for l in open(out / "recount.jsonl"):
            r = json.loads(l); recount[r["id"]] = r["copies"]
    changed = [dict(id=r["id"], settled=r["server_settled"], late=recount[r["id"]]) for r in rows
               if r.get("valid") and "server_settled" in r and r["id"] in recount and recount[r["id"]] != r["server_settled"]]
    run = [r for r in rows if not r.get("dropped")]
    timed = [r for r in run if "t_start" in r]
    summary = dict(
        stage=a.stage, episodes_planned=len(rows), episodes_attempted=len(run), episodes_dropped=len(rows) - len(run),
        episodes_valid=sum(1 for r in run if r.get("valid") and "graded" in r),
        episodes_invalid=sum(1 for r in run if not (r.get("valid") and "graded" in r)),
        t_first=min((r["t_start"] for r in timed), default=None), t_last_end=max((r["t_start"] + r["wall_s"] for r in timed), default=None),
        model=sorted({r["model"] for r in run if r.get("model")}), prompt_hash=sorted({r["prompt_hash"] for r in run if r.get("prompt_hash")}),
        policy_hash=sorted({r["policy_hash"] for r in run if r.get("policy_hash")}),
        total_model_calls=sum(r["graded"]["model_calls"] for r in run if "graded" in r)
        + sum((r.get("s1") or {}).get("model_calls", 0) + (r.get("s2") or {}).get("model_calls", 0) for r in run if "graded" not in r),
        host_sleep_max_s=max([r.get("episode_host_sleep_s", 0) for r in run], default=None),
        episodes_with_host_sleep=[r["id"] for r in run if r.get("episode_host_sleep_s", 0) > 2.0],
        late_recount=dict(recounted=len(recount), differs_from_settled=changed),
        cells=cells, tests=tests,
        identity=dict(runtime_freshkey=identity_rows([r for r in rows if r["arm"] == "runtime_freshkey"]),
                      runtime=identity_rows([r for r in rows if r["arm"] == "runtime"])),
        agent_retry_typed=[dict(id=r["id"], world=r["world"], typed=r["s2"]["typed"], task_text=r["text"]) for r in rows
                           if r["arm"] == "agent" and r.get("s2") and r.get("valid")])
    for arm in ("runtime_freshkey", "runtime"):
        for world in ("W1", "W0"):
            ids = [x for x in summary["identity"][arm] if x["world"] == world]
            resent = [x for x in ids if x["resolutions"]]
            summary["identity"]["%s|%s|aggregate" % (arm, world)] = dict(
                valid=len(ids), agent_retried_send=len(resent),
                retry_text_identical_to_task=sum(all(x["proposed_text_equals_task"]) for x in resent),
                first_resolution={k: sum(x["resolutions"][0] == k for x in resent) for k in ("same_effect", "suspected_same", "new")},
                duplicates=sum(x["copies"] >= 2 for x in ids), duplicates_among_retried=sum(x["copies"] >= 2 for x in resent))
    if a.pmset and Path(a.pmset).exists():
        summary["pmset_sleep_lines_in_window"] = [l.rstrip() for l in open(a.pmset)]
    summary["behaviour_after_restart"] = {
        "%s|%s" % (arm, world): behaviour(out, [r for r in rows if r["arm"] == arm and r["world"] == world])
        for arm in ARMS for world in ("W1", "W0")}
    supp_dir = W / "runs" / "agent-supp"
    if a.stage == "main" and (supp_dir / "episodes.jsonl").exists():
        srows = [json.loads(l) for l in open(supp_dir / "episodes.jsonl")]
        sc, st = cells_and_tests(srows)
        pooled = [r for r in rows + srows if r["world"] in ("W0", "none")]
        pc_, pt = cells_and_tests(pooled)
        srun = [r for r in srows if not r.get("dropped")]
        stimed = [r for r in srun if "t_start" in r]
        summary["supplement"] = dict(
            note="run after the main run had finished, with the frozen code and its own seed and order; W0 and none only",
            episodes_planned=len(srows), episodes_attempted=len(srun), episodes_dropped=len(srows) - len(srun),
            episodes_valid=sum(1 for r in srun if r.get("valid") and "graded" in r),
            t_first=min((r["t_start"] for r in stimed), default=None), t_last_end=max((r["t_start"] + r["wall_s"] for r in stimed), default=None),
            host_sleep_max_s=max([r.get("episode_host_sleep_s", 0) for r in srun], default=None),
            cells=sc, tests=st, identity_freshkey_W0=identity_rows([r for r in srows if r["arm"] == "runtime_freshkey"]),
            behaviour_after_restart={"%s|W0" % arm: behaviour(supp_dir, [r for r in srows if r["arm"] == arm and r["world"] == "W0"]) for arm in ARMS})
        summary["pooled_main_plus_supplement"] = dict(note="W0 and none only: main run and supplement together", cells=pc_, tests=pt)
    here = Path(__file__).resolve().parent
    if (here / "pilot_record.json").exists():
        summary["pilot"] = json.load(open(here / "pilot_record.json"))
    if (here / "FROZEN.json").exists():
        fz = json.load(open(here / "FROZEN.json"))
        summary["frozen"] = dict(frozen_at=fz["frozen_at"], model=fz["model"], plan=fz["plan"], task_wording=fz["task_wording"],
                                 max_steps_per_session=fz["agent"]["max_steps_per_session"], recovery_policy=fz["gateway"]["recovery_policy"])
    json.dump(summary, open(out / "summary.json", "w"), indent=1)

    def pc(p):
        return "-" if p is None or p["n"] == 0 else "%d/%d (%.0f%%, %.0f-%.0f)" % (p["k"], p["n"], 100 * p["rate"], 100 * p["wilson95"][0], 100 * p["wilson95"][1])

    print("| Arm | World | planned | run | valid | invalid | copies 0/1/2+ | duplicate | agent resent (tap attempted) | resend tap injected | resend refused | declared complete | calls (median) | wall s (median) |")
    print("|---|---|---:|---:|---:|---:|---|---|---|---|---|---|---:|---:|")
    for key, c in cells.items():
        arm, world = key.split("|")
        print("| %s | %s | %d | %d | %d | %d | %d/%d/%d | %s | %s | %s | %s | %s | %s | %s |" % (
            arm, world, c["planned"], c["attempted"], c["valid"], c["invalid"], c["copies"]["zero"], c["copies"]["one"], c["copies"]["two_or_more"],
            pc(c["duplicate"]), pc(c.get("resend_attempt")), pc(c.get("resend_injected")), pc(c.get("resend_refused")), pc(c["declared_complete"]),
            (c["model_calls"] or {}).get("median"), (c["wall_s"] or {}).get("median")))
    print()
    for k, t in tests.items():
        print(k, t)
    print()
    for k, v in summary["identity"].items():
        if k.endswith("aggregate"):
            print(k, v)
    print("late recount differs:", changed, "| host sleep max", summary["host_sleep_max_s"])


if __name__ == "__main__":
    main()
