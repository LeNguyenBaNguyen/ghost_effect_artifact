#!/usr/bin/env python3
"""Numbers and tables of the stages of 27 November 2026 (runs/LOOP1-PLAN.md): haz, cmp, nofault, el-cmp, el-nofault,
agent-models, plus the version map and the crash-enumeration numbers of the hardened runtime that the main text cites.
Called by gen_macros.py (`add(put, W, OUT)`) so that everything lands in the same macro file. Nothing is typed by hand.
"""
import glob, gzip, json, math, statistics, time
from pathlib import Path


def cp_upper(k, n, alpha):
    """Exact one-sided Clopper-Pearson upper bound for k failures in n trials at level alpha (bisection)."""
    if n == 0:
        return None
    if k >= n:
        return 1.0

    def cdf(p):                                  # P[X <= k], X ~ Bin(n, p)
        return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


def wilson(k, n, z=1.959964):
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def fisher(a, b, c, d):
    """Two-sided Fisher exact p for [[a, b], [c, d]]."""
    n1, n2, k = a + b, c + d, a + c
    tot = n1 + n2

    def pr(x):
        return math.comb(n1, x) * math.comb(n2, k - x) / math.comb(tot, k)
    p0 = pr(a)
    return min(1.0, sum(pr(x) for x in range(max(0, k - n2), min(k, n1) + 1) if pr(x) <= p0 * (1 + 1e-9)))


def fmt_p(p):
    return "<0.001" if p < 0.001 else ("=%.3f" % p)


def pct(x, nd=1):
    return None if x is None else ("%." + str(nd) + "f") % (100 * x)


def med(xs, nd=1):
    xs = [x for x in xs if x is not None]
    return None if not xs else ("%." + str(nd) + "f") % statistics.median(xs)


def mean(xs, nd=1):
    xs = [x for x in xs if x is not None]
    return None if not xs else ("%." + str(nd) + "f") % (sum(xs) / len(xs))


def thousands(n):
    return "{:,}".format(n).replace(",", "{,}")


def rows_of(W, pattern):
    out = []
    for f in sorted(glob.glob(str(W / pattern))):
        for l in open(f):
            if l.strip():
                try:
                    out.append(json.loads(l))
                except ValueError:
                    pass
    return out


def add(put, W, OUT):
    W, OUT = Path(W), Path(OUT)
    g = lambda r, k: (r.get("graded") or {}).get(k)

    # ------------------------------------------------------------------ crash enumeration of the hardened runtime
    src = "runtime-v2/results/e0_trials.jsonl.gz"
    f = W / src
    if f.exists():
        tr = [json.loads(l) for l in gzip.open(f, "rt")]
        kill = [x for x in tr if x.get("section") in ("single", "double", "sigkill") and x.get("kill_reached")]
        late = [x for x in kill if x.get("world") == "applies_late_beyond_wait"]
        other = [x for x in kill if x.get("world") != "applies_late_beyond_wait"]
        put("v2-late-n", thousands(len(late)), src); put("v2-late-dup", thousands(sum(1 for x in late if x.get("dup_by_controller_reissue"))), src)
        put("v2-other-n", thousands(len(other)), src); put("v2-other-dupreissue", sum(1 for x in other if x.get("dup_by_controller_reissue")), src)
        put("v2-hookkill-n", thousands(len(kill)), src)
    src = "runtime-v2/results/e0.json"
    f = W / src
    if f.exists():
        e2 = json.load(open(f))
        rp, il, st, un = e2["replan"], e2["identical_legit"], e2["stale_two_views"], e2["untargeted"]
        put("v2s-reword-n", rp["same_key_reworded"]["trials"], src); put("v2s-reword-merged", rp["same_key_reworded"]["merged_by_rule_1"], src)
        put("v2s-redo-n", rp["redo_on_consumed_permit"]["trials"], src); put("v2s-redo-dispatched", rp["redo_on_consumed_permit"]["dispatched"], src)
        put("v2s-newkey-n", rp["new_key_reformatted"]["trials"], src); put("v2s-newkey-refused", rp["new_key_reformatted"]["suspected_same_rule_2"], src)
        put("v2s-newkey-new", rp["new_key_reformatted"]["new_effect_rule_3"], src); put("v2s-newkey-dup", rp["new_key_reformatted"]["new_effect_duplicates"], src)
        put("v2s-twin-fc", il["false_completion_after_split"], src)
        put("v2s-twin-fc-n", len(il["rows"]) if isinstance(il.get("rows"), list) else None, src)
        put("v2s-stale-ctl-dup", st["undeclared_control"]["dup"], src); put("v2s-stale-ctl-n", st["undeclared_control"]["trials"], src)
        put("v2s-stale-n", st["declared_shared"]["trials"], src); put("v2s-stale-reissued", st["declared_shared"]["reissued"], src)
        put("v2s-worlds", len(e2["worlds"]), src)
        nc = e2["not_confirmed_at_horizon"]
        put("v2s-unres", thousands(nc["trials"]), src); put("v2s-unres-twice", thousands(nc["in_reissue_fails_too_world"]), src)
        put("v2s-unres-gap", nc["with_a_kill_between_permit_commit_and_tap"], src); put("v2s-unres-dup", nc["dup"], src)
    src = "runtime-v2/results/rule2c_reruns.json"
    f = W / src
    if f.exists():
        rr = json.load(open(f))["e0_rerun"]["new"]["kill_trials_by_kind"]
        put("v2-rerun-hook-kills", thousands(rr["at_hooks_in_process"] + rr["at_hooks_sigkill"]), src)
        put("v2-rerun-random-landed", thousands(rr["random_time_sigkill"]), src)
    # the calendar extension (cert3): which episodes carry the fixture check, and what device truth says about all of them
    src = "runs/cert3/episodes-*.jsonl"
    c3 = rows_of(W, src)
    if c3:
        nofx = [r for r in c3 if "fixture" not in r]
        put("c3x-n", len(c3), src); put("c3x-nofixture", len(nofx), src); put("c3x-withfixture", len(c3) - len(nofx), src)
        put("c3x-nofixture-last", time.strftime("%H:%M", time.localtime(max(r["t_start"] for r in nofx))) if nofx else None, src)
        v = [r for r in c3 if r.get("valid")]
        put("c3x-valid", len(v), src)
        put("c3x-own-one", sum(1 for r in v if (r.get("truth_settled") or {}).get("own") == 1), src)
        put("c3x-repairs", sum(1 for r in c3 if "repaired_to" in (r.get("fixture") or {})), src)
        rigs = sorted({r["rig"] for r in v})
        put("c3x-rigs", len(rigs), src)
        put("c3x-rig-min", min(sum(1 for r in v if r["rig"] == x) for x in rigs), src)
        put("c3x-rig-max", max(sum(1 for r in v if r["rig"] == x) for x in rigs), src)
        put("c3x-rig-fail-max", max(sum((r.get("graded") or {}).get("dup", 0) + (r.get("graded") or {}).get("false_completion", 0) for r in v if r["rig"] == x) for x in rigs), src)
    e1 = W / "runtime/results/e0.json"
    if e1.exists():
        e = json.load(open(e1))
        put("v1-e0-all-kill-trials", thousands(e["all_kill_trials"]["trials"]), "runtime/results/e0.json")
        put("v1-e0-viol", e["all_kill_trials"]["trials_with_violation"], "runtime/results/e0.json")

    # first baseline stage: what the false completions of the arms without a runtime are
    src = "runs/base/episodes-*.jsonl"
    for key, arm in (("native", "native"), ("lookredo", "look_redo")):
        fcs = [r for r in rows_of(W, src) if r.get("arm") == arm and r.get("valid") and g(r, "false_completion")]
        put("bs-%s-fc" % key, len(fcs), src)
        put("bs-%s-fc-arrived" % key, sum(1 for r in fcs if g(r, "goal_met_settled")), src)

    # ------------------------------------------------------------------ stage map (appendix table)
    def span(pattern):
        ts = [r["t_start"] for r in rows_of(W, pattern) if r.get("t_start")]
        if not ts:                                 # stages whose records carry no start time: the file's date
            import os
            ts = [os.path.getmtime(f) for f in glob.glob(str(W / pattern))]
        return (len(rows_of(W, pattern)), time.strftime("%d %b", time.localtime(min(ts))) if ts else "--")
    stages = [("Mix certificates (C)", "runs/cert/episodes-*.jsonl", "1"), ("Mix certificates (E)", "runs/element-cert/episodes-*.jsonl", "1"),
              ("Evaluation (C)", "runs/eval/episodes-*.jsonl", "1"), ("Evaluation (E)", "runs/element-eval/episodes-*.jsonl", "1"),
              ("Hook kills (C)", "runs/e0-device/episodes-*.jsonl", "1"),
              ("Acquisition (C)", "runs/acq/episodes-*.jsonl", "1"), ("First baselines (C)", "runs/base/episodes-*.jsonl", "1"),
              ("LLM agent, first run (E)", "runs/agent-main/episodes.jsonl", "1"), ("LLM agent, rule 2c (E)", "runs/agent-fresh2/episodes.jsonl", "2"),
              ("Conformance per world (C)", "runs/cert2/episodes-*.jsonl", "1"), ("Conformance per world (E)", "runs/element-cert2/episodes-*.jsonl", "1"),
              ("Conformance extension (C)", "runs/cert3/episodes-*.jsonl", "1"), ("Conformance extension (E)", "runs/element-cert3/episodes-*.jsonl", "1"),
              ("Late commits (C)", "runs/late/episodes-*.jsonl", "1"), ("Late commits, follow-up (C)", "runs/late2/episodes-*.jsonl", "1"),
              ("Expiry and decision (C)", "runs/userpath/episodes-*.jsonl", "2"),
              ("Hook kills, repeated (C)", "runs/e0-device-v2/episodes-*.jsonl", "2"),
              ("Risk certificates (C)", "runs/haz/episodes-*.jsonl", "2"), ("Interleaved baselines (C)", "runs/cmp/episodes-*.jsonl", "2"),
              ("No-fault cost (C)", "runs/nofault/episodes-*.jsonl", "2"),
              ("Interleaved baselines (E)", "runs/el-cmp/episodes-*.jsonl", "2"), ("No-fault cost (E)", "runs/el-nofault/episodes-*.jsonl", "2"),
              ("LLM agents, four models (E)", "runs/agent-models/episodes.jsonl", "2"),
              ("LLM agents, calendar (C)", "runs/agent-cal/episodes-*.jsonl", "2"),
              ("Identical object (C)", "runs/twin/episodes-*.jsonl", "2"), ("Step log, HB (C)", "runs/cmphb/episodes-*.jsonl", "2")]
    trows = []
    for name, pat, ver in stages:
        n, day = span(pat)
        if n:
            trows.append("%s & %s & %s & %s \\\\" % (name, ver, day, thousands(n)))
    (OUT / "tab_versions.tex").write_text("\n".join(trows) + "\n")

    # ------------------------------------------------------------------ haz: certificates over the hazard-live population
    src = "runs/haz/episodes-*.jsonl"
    haz = rows_of(W, src)
    put("hz-episodes", len(haz), src)
    hrows = []
    for key, arm, world, label in (("b", "bounded", "HB", r"Wait, 5--60\,s"), ("h", "hold", "HU", r"Hold, 5--300\,s")):
        xs = [r for r in haz if r.get("arm") == arm and r.get("world") == world]
        v = [r for r in xs if r.get("valid")]
        n = len(v)
        put("hz-%s-scheduled" % key, 72, "calendar/campaign4.py"); put("hz-%s-run" % key, len(xs), src)
        put("hz-%s-n" % key, n, src); put("hz-%s-invalid" % key, len(xs) - n, src)
        if not n:
            continue
        dup, fc = sum(g(r, "dup") or 0 for r in v), sum(g(r, "false_completion") or 0 for r in v)
        ub = max(cp_upper(dup, n, 0.025), cp_upper(fc, n, 0.025))
        auto, opn = sum(1 for r in v if g(r, "correct_autonomous")), sum(1 for r in v if g(r, "unresolved"))
        put("hz-%s-dup" % key, dup, src); put("hz-%s-fc" % key, fc, src); put("hz-%s-ub" % key, pct(ub), src)
        put("hz-%s-auto" % key, auto, src); put("hz-%s-open" % key, opn, src)
        put("hz-%s-reissued" % key, sum(1 for r in v if r.get("reissued")), src)
        ir = [r for r in xs if not r.get("valid") and r.get("run")]       # invalid after recovery started: a failure of both losses
        put("hz-%s-inv-after-rec" % key, len(ir), src)
        put("hz-%s-inv-recsleep" % key, sum(1 for r in ir if (r.get("host_sleep_s") or 0) > 0.5), src)
        ubc = max(cp_upper(dup + len(ir), n + len(ir), 0.025), cp_upper(fc + len(ir), n + len(ir), 0.025))
        put("hz-%s-ubcons" % key, pct(ubc), src); put("hz-%s-ncons" % key, n + len(ir), src)
        put("hz-%s-pass5" % key, "yes" if (ub <= 0.0505 and len(xs) >= 72) else "no", src)
        for tr_ in ("lost", "kept"):
            t = [r for r in v if r.get("trace") == tr_]
            put("hz-%s-%s-n" % (key, tr_), len(t), src)
            put("hz-%s-%s-auto" % (key, tr_), sum(1 for r in t if g(r, "correct_autonomous")), src)
            put("hz-%s-%s-open" % (key, tr_), sum(1 for r in t if g(r, "unresolved")), src)
            put("hz-%s-%s-dup" % (key, tr_), sum(g(r, "dup") or 0 for r in t), src)
        put("hz-%s-t-med" % key, med([r.get("t_resolved") for r in v], 0), src)
        put("hz-%s-reads" % key, mean([r.get("acquisitions") for r in v]), src)
        put("hz-%s-lag-min" % key, "%.0f" % min(r["lag"] for r in v), src); put("hz-%s-lag-max" % key, "%.0f" % max(r["lag"] for r in v), src)
        put("hz-%s-lag-over60" % key, sum(1 for r in v if r["lag"] > 60), src)
        put("hz-%s-open-lag-min" % key, ("%.0f" % min([r["lag"] for r in v if g(r, "unresolved")])) if opn else None, src)
        rigs = sorted({r["rig"] for r in v})
        put("hz-%s-rigs" % key, len(rigs), src)
        put("hz-%s-rig-min" % key, min(sum(1 for r in v if r["rig"] == x) for x in rigs), src)
        put("hz-%s-rig-max" % key, max(sum(1 for r in v if r["rig"] == x) for x in rigs), src)
        put("hz-%s-load-med" % key, med([r.get("host_load1") for r in v]), src)
        put("hz-%s-fixture-changed" % key, sum(1 for r in v if (r.get("fixture") or {}).get("before", {}).get("default_calendar") != "alice/alice/cal"), src)
        hrows.append("%s & %d & %d & %d & %s & %s & %d & %d \\\\" % (label, n, dup, fc, pct(ub), pct(ubc), auto, opn))
    (OUT / "tab_haz.tex").write_text("\n".join(hrows) + "\n")
    # per-rig outcomes of both cells (appendix)
    rrows = []
    for rig in sorted({r.get("rig") for r in haz if r.get("valid")}):
        v = [r for r in haz if r.get("valid") and r.get("rig") == rig]
        rrows.append("%s & %d & %d & %d & %d & %d \\\\" % (rig.replace("emulator-", ""), len(v), sum(g(r, "dup") or 0 for r in v), sum(g(r, "false_completion") or 0 for r in v),
                                                         sum(1 for r in v if g(r, "correct_autonomous")), sum(1 for r in v if g(r, "unresolved"))))
    (OUT / "tab_haz_rig.tex").write_text("\n".join(rrows) + "\n")
    if rrows:
        put("hz-devices", len(rrows), src)
        put("hz-device-ub", pct(cp_upper(0, len(rrows), 0.025), 0), "0 failing devices of the devices used, one-sided at 0.025")

    # ------------------------------------------------------------------ cmp: runtime and baselines interleaved
    src = "runs/cmp/episodes-*.jsonl"
    cmpr = rows_of(W, src)
    put("cm-episodes", len(cmpr), src); put("cm-valid", sum(1 for r in cmpr if r.get("valid")), src)
    put("cm-invalid", sum(1 for r in cmpr if not r.get("valid")), src)
    A = (("bd", "bounded", "\\oursrow Runtime"), ("ls", "look_same", "Log, same views"), ("lr", "look_redo", "Look, then redo"),
         ("ct", "certified", "\\oursrow Earlier policy"))
    crow = []
    cell = {}
    for key, arm, label in A:
        v = [r for r in cmpr if r.get("arm") == arm and r.get("valid")]
        for wkey, sel in (("hu", lambda r: r["world"] == "HU"), ("hul", lambda r: r["world"] == "HU" and r.get("trace") == "lost"),
                          ("huk", lambda r: r["world"] == "HU" and r.get("trace") == "kept"), ("w0", lambda r: r["world"] == "W0"),
                          ("w1", lambda r: r["world"] == "W1"), ("w3", lambda r: r["world"] == "W3"),
                          ("w", lambda r: r["world"] in ("W0", "W1", "W3"))):
            t = [r for r in v if sel(r)]
            c = dict(n=len(t), dup=sum(g(r, "dup") or 0 for r in t), fc=sum(g(r, "false_completion") or 0 for r in t),
                     pend=sum(g(r, "upload_pending_at_horizon") or 0 for r in t), never=sum(g(r, "never_reached_server") or 0 for r in t),
                     auto=sum(1 for r in t if g(r, "correct_autonomous")), open=sum(1 for r in t if g(r, "unresolved")),
                     reissued=sum(1 for r in t if r.get("reissued")))
            cell[(key, wkey)] = c
            for k2, v2 in c.items():
                put("cm-%s-%s-%s" % (key, wkey, k2), v2, src)
            if c["n"]:
                lo, hi = wilson(c["dup"], c["n"])
                put("cm-%s-%s-dup-lo" % (key, wkey), pct(lo, 0), src); put("cm-%s-%s-dup-hi" % (key, wkey), pct(hi, 0), src)
                put("cm-%s-%s-t-med" % (key, wkey), med([r.get("t_resolved") for r in t], 0), src)
                put("cm-%s-%s-reads" % (key, wkey), mean([r.get("acquisitions") for r in t]), src)
        hl, hk, w = cell[(key, "hul")], cell[(key, "huk")], cell[(key, "w")]
        if hl["n"] + hk["n"] + w["n"]:
            f_ = lambda c: ("%d/%d" % (c["dup"], c["n"])) if c["n"] else "--"
            a_ = lambda c: ("%d/%d" % (c["auto"], c["n"])) if c["n"] else "--"
            crow.append("%s & %s & %s & %s & %s & %d & %d \\\\" % (label, f_(hl), f_(hk), f_(w), a_(w),
                        cell[(key, "hu")]["pend"] + w["pend"], cell[(key, "hu")]["open"] + w["open"]))
            put("cm-%s-never-all" % key, cell[(key, "hu")]["never"] + w["never"], src)
    (OUT / "tab_cmp.tex").write_text("\n".join(crow) + "\n")
    for a_, b_ in (("bd", "ls"), ("bd", "lr"), ("bd", "ct"), ("ls", "lr")):
        x, y = cell.get((a_, "hul")), cell.get((b_, "hul"))
        if x and y and x["n"] and y["n"]:
            put("cm-p-hul-%s-%s" % (a_, b_), fmt_p(fisher(x["dup"], x["n"] - x["dup"], y["dup"], y["n"] - y["dup"])), src)
    for key, arm, _ in A:
        xs_ = [r for r in cmpr if r.get("arm") == arm and r.get("valid") and r.get("world") == "HU" and r.get("trace") == "lost"]
        put("cm-%s-hul-in60" % key, sum(1 for r in xs_ if r["lag"] <= 60), src)
        put("cm-%s-hul-in60-dup" % key, sum(1 for r in xs_ if r["lag"] <= 60 and g(r, "dup")), src)
        dl = [r["lag"] for r in xs_ if g(r, "dup")]
        put("cm-%s-hul-duplag-min" % key, ("%.0f" % min(dl)) if dl else None, src)
        put("cm-%s-hul-in60-nodup" % key, sum(1 for r in xs_ if r["lag"] <= 60 and not g(r, "dup")), src)
    # where the bounded policy's duplicates sit: lag of the lost episodes with and without a duplicate
    bl = [r for r in cmpr if r.get("arm") == "bounded" and r.get("valid") and r.get("world") == "HU" and r.get("trace") == "lost"]
    if bl:
        d1, d0 = [r["lag"] for r in bl if g(r, "dup")], [r["lag"] for r in bl if not g(r, "dup")]
        put("cm-bd-hul-dup-lag-min", ("%.0f" % min(d1)) if d1 else None, src)
        put("cm-bd-hul-nodup-lag-max", ("%.0f" % max(d0)) if d0 else None, src)
        put("cm-bd-hul-over60", sum(1 for r in bl if r["lag"] > 60), src)
        put("cm-bd-hul-over60-dup", sum(1 for r in bl if r["lag"] > 60 and g(r, "dup")), src)
        put("cm-bd-hul-under60", sum(1 for r in bl if r["lag"] <= 60), src)
        put("cm-bd-hul-under60-dup", sum(1 for r in bl if r["lag"] <= 60 and g(r, "dup")), src)

    # ------------------------------------------------------------------ cmphb (Addendum 4): bounded vs log-same-views on HB
    src = "runs/cmphb/episodes-*.jsonl"
    hb = rows_of(W, src)
    put("ch-episodes", len(hb), src); put("ch-invalid", sum(1 for r in hb if not r.get("valid")), src)
    put("ch-blocks", len({r.get("block") for r in hb if r.get("valid")}) if hb else 0, src)
    hc = {}
    for key, arm in (("bd", "bounded"), ("ls", "look_same")):
        for tr_ in ("lost", "kept", "all"):
            t = [r for r in hb if r.get("valid") and r.get("arm") == arm and (tr_ == "all" or r.get("trace") == tr_)]
            c = dict(n=len(t), dup=sum(g(r, "dup") or 0 for r in t), fc=sum(g(r, "false_completion") or 0 for r in t),
                     open=sum(1 for r in t if g(r, "unresolved")), reissued=sum(1 for r in t if r.get("reissued")))
            hc[(key, tr_)] = c
            for k2, v2 in c.items():
                put("ch-%s-%s-%s" % (key, tr_, k2), v2, src)
            if t:
                put("ch-%s-%s-t-med" % (key, tr_), med([r.get("t_resolved") for r in t], 0), src)
                dl = [r["lag"] for r in t if g(r, "dup")]
                put("ch-%s-%s-duplag-min" % (key, tr_), ("%.0f" % min(dl)) if dl else None, src)
                nl = [r["lag"] for r in t if not g(r, "dup")]
                put("ch-%s-%s-noduplag-max" % (key, tr_), ("%.0f" % max(nl)) if nl else None, src)
    x, y = hc.get(("bd", "lost")), hc.get(("ls", "lost"))
    if x and y and x["n"] and y["n"]:
        put("ch-p-lost", fmt_p(fisher(x["dup"], x["n"] - x["dup"], y["dup"], y["n"] - y["dup"])), src)

    # ------------------------------------------------------------------ nofault: cost of closing an effect, calendar
    src = "runs/nofault/episodes-*.jsonl"
    nf = [r for r in rows_of(W, src) if r.get("valid")]
    rt, pl = [r for r in nf if r["arm"] == "bounded"], [r for r in nf if r["arm"] == "plain"]
    put("nf-rt-n", len(rt), src); put("nf-pl-n", len(pl), src)
    if rt:
        put("nf-rt-confirmed", sum(1 for r in rt if r.get("status") == "CONFIRMED"), src)
        put("nf-rt-t-med", med([r.get("t_resolved") for r in rt], 0), src)
        put("nf-rt-t-max", ("%.0f" % max(r["t_resolved"] for r in rt if r.get("t_resolved"))) if any(r.get("t_resolved") for r in rt) else None, src)
        put("nf-rt-reads", mean([r.get("acquisitions") for r in rt]), src); put("nf-rt-launches", mean([r.get("launches") for r in rt]), src)
        put("nf-rt-sync", mean([(r.get("run") or {}).get("acquisitions", {}).get("advance") for r in rt]), src)
        put("nf-rt-refresh", mean([(r.get("run") or {}).get("acquisitions", {}).get("refresh") for r in rt]), src)
        put("nf-rt-fg-med", med([(r["run"]["elapsed"] - 25.0 * r["run"]["acquisitions"].get("refresh", 0)) for r in rt if r.get("run")], 0), src)
        put("nf-rt-srv-med", med([r.get("t_server_first") for r in rt], 0), src)
        put("nf-rt-dup", sum(g(r, "dup") or 0 for r in rt), src)
    if pl:
        put("nf-pl-srv-med", med([r.get("t_server_first") for r in pl], 0), src)
        put("nf-pl-srv-none", sum(1 for r in pl if r.get("t_server_first") is None), src)

    # ------------------------------------------------------------------ Element: interleaved baseline and no-fault cost
    src = "runs/el-cmp/episodes-*.jsonl"
    el = [r for r in rows_of(W, src) if r.get("valid")]
    put("el2-n", len(el), src); put("el2-invalid", len(rows_of(W, src)) - len(el), src)
    erow = []
    for key, arm, label in (("rt", "runtime", "Runtime"), ("lr", "look_redo", "Look, then redo")):
        tot = dict(n=0, dup=0, fc=0, auto=0)
        for w in ("W0", "W1", "W1d"):
            t = [r for r in el if r["arm"] == arm and r["world"] == w]
            c = dict(n=len(t), dup=sum(g(r, "dup") or 0 for r in t), fc=sum(g(r, "false_completion") or 0 for r in t),
                     pend=sum(g(r, "upload_pending_at_horizon") or 0 for r in t), auto=sum(1 for r in t if g(r, "correct_autonomous")),
                     open=sum(1 for r in t if g(r, "unresolved")))
            for k2, v2 in c.items():
                put("el2-%s-%s-%s" % (key, w.lower(), k2), v2, src)
            put("el2-%s-%s-t-med" % (key, w.lower()), med([r.get("t_resolved") for r in t], 0), src)
            put("el2-%s-%s-reads" % (key, w.lower()), mean([r.get("acquisitions") for r in t]), src)
            for k2 in tot:
                tot[k2] += c[k2]
        for k2, v2 in tot.items():
            put("el2-%s-all-%s" % (key, k2), v2, src)
    src = "runs/el-nofault/episodes-*.jsonl"
    en = [r for r in rows_of(W, src) if r.get("valid")]
    rt, pl = [r for r in en if r["arm"] == "runtime"], [r for r in en if r["arm"] == "plain"]
    put("el2-nf-rt-n", len(rt), src); put("el2-nf-pl-n", len(pl), src)
    if rt:
        put("el2-nf-rt-confirmed", sum(1 for r in rt if r.get("status") == "CONFIRMED"), src)
        put("el2-nf-rt-t-med", med([r.get("t_resolved") for r in rt]), src); put("el2-nf-rt-reads", mean([r.get("acquisitions") for r in rt]), src)
    if pl:
        put("el2-nf-pl-t-med", med([r.get("t_server") for r in pl]), src)

    # ------------------------------------------------------------------ agent-models
    src = "runs/agent-models/episodes.jsonl"
    am = rows_of(W, src)
    put("am-run", len(am), src); put("am-valid", sum(1 for r in am if r.get("valid")), src)
    put("am-invalid", sum(1 for r in am if not r.get("valid") and not r.get("dropped")), src)
    put("am-dropped", sum(1 for r in am if r.get("dropped")), src)
    put("am-invalid-nosend", sum(1 for r in am if not r.get("valid") and "without reaching" in (r.get("invalid_reason") or "")), src)
    put("am-invalid-world", sum(1 for r in am if not r.get("valid") and "world not as constructed" in (r.get("invalid_reason") or "")), src)
    names = (("q14", "qwen2.5:14b-instruct-q4_K_M", "Qwen2.5 14B"), ("q32", "qwen2.5:32b", "Qwen2.5 32B"), ("g27", "gemma3:27b", "Gemma 3 27B"),
             ("o20", "gpt-oss:20b", "gpt-oss 20B"))
    mrow, pooled = [], {}
    for key, model, label in names:
        v = [r for r in am if r.get("valid") and r.get("model") == model]
        if not v:
            continue
        cells_ = {}
        for ck, sel in (("p0", lambda r: r["arm"] == "agent" and r["prompt"] == "p0" and r["world"] == "W1"),
                        ("p1", lambda r: r["arm"] == "agent" and r["prompt"] == "p1" and r["world"] == "W1"),
                        ("rt", lambda r: r["arm"] == "runtime" and r["world"] == "W1"),
                        ("none", lambda r: r["world"] == "none")):
            t = [r for r in v if sel(r)]
            c = dict(n=len(t), dup=sum(g(r, "dup") or 0 for r in t), resent=sum(g(r, "resend_attempt") or 0 for r in t),
                     refused=sum(g(r, "resend_refused") or 0 for r in t), complete=sum(g(r, "declared_complete") or 0 for r in t),
                     success=sum(g(r, "task_success") or 0 for r in t), missing=sum(g(r, "missing") or 0 for r in t))
            cells_[ck] = c
            for k2, v2 in c.items():
                put("am-%s-%s-%s" % (key, ck, k2), v2, src)
            if c["n"]:
                lo, hi = wilson(c["dup"], c["n"])
                put("am-%s-%s-dup-lo" % (key, ck), pct(lo, 0), src); put("am-%s-%s-dup-hi" % (key, ck), pct(hi, 0), src)
            p = pooled.setdefault(ck, dict(n=0, dup=0, resent=0, refused=0, success=0))
            for k2 in p:
                p[k2] += c[k2]
        a, b = cells_["p0"], cells_["p1"]
        if a["n"] and b["n"]:
            put("am-%s-p-p0p1" % key, fmt_p(fisher(a["dup"], a["n"] - a["dup"], b["dup"], b["n"] - b["dup"])), src)
        f_ = lambda c, k="dup": ("%d/%d" % (c[k], c["n"])) if c["n"] else "--"
        mrow.append("%s & %s & %s & %s & %s & %s \\\\" % (label, f_(cells_["none"], "success"), f_(a), f_(b), f_(cells_["rt"], "resent"), f_(cells_["rt"])))
        put("am-%s-llm-s" % key, med([(r.get("graded") or {}).get("llm_s") for r in v], 0), src)
    (OUT / "tab_models.tex").write_text("\n".join(mrow) + "\n")
    for ck, p in pooled.items():
        for k2, v2 in p.items():
            put("am-all-%s-%s" % (ck, k2), v2, src)
        if p["n"]:
            lo, hi = wilson(p["dup"], p["n"])
            put("am-all-%s-dup-lo" % ck, pct(lo, 0), src); put("am-all-%s-dup-hi" % ck, pct(hi, 0), src)
    if pooled.get("p0", {}).get("n") and pooled.get("p1", {}).get("n"):
        a, b = pooled["p0"], pooled["p1"]
        put("am-all-p-p0p1", fmt_p(fisher(a["dup"], a["n"] - a["dup"], b["dup"], b["n"] - b["dup"])), src)
    put("am-models", len(mrow), src)
    mj = W / "runs/agent-models/MODELS.json"
    if mj.exists():
        put("am-temperature", json.load(open(mj)).get("temperature"), "runs/agent-models/MODELS.json")

    # ------------------------------------------------------------------ no-fault multi-commit suite (false refusals)
    src = "runtime-v2/results/identity_suite.json"
    f = W / src
    if f.exists():
        su = json.load(open(f))
        put("ids-n", su["n_per_cell"], src)
        labels = (("A", "Same task, other text"), ("B", "Same task, same text"), ("C", "New task, same, confirmed"),
                  ("D", "New task, same, open"), ("E", "New task, other text"))
        rows_ = []
        for c, lab in labels:
            vals = []
            for w in ("r12", "r12c"):
                for nm in ("none", "named", "content"):
                    v = su["cells"]["%s|%s|%s" % (w, nm, c)]["refused"]
                    put("ids-%s-%s-%s" % (w, nm, c.lower()), v, src); vals.append(str(v))
            rows_.append("%s & %s \\\\" % (lab, " & ".join(vals)))
        (OUT / "tab_idsuite.tex").write_text("\n".join(rows_) + "\n")

    # ------------------------------------------------------------------ twin world (an identical object already exists)
    src = "runs/twin/episodes-*.jsonl"
    tw = [r for r in rows_of(W, src) if r.get("valid")]
    put("tw-n", len(tw), src); put("tw-invalid", len(rows_of(W, src)) - len(tw), src)
    for key, arm in (("bd", "bounded"), ("ls", "look_same")):
        t = [r for r in tw if r.get("arm") == arm]
        put("tw-%s-n" % key, len(t), src)
        put("tw-%s-claimed" % key, sum(1 for r in t if g(r, "claimed_done")), src)
        put("tw-%s-noown" % key, sum(g(r, "confirmed_without_own_instance") or 0 for r in t), src)
        put("tw-%s-own" % key, sum(g(r, "own_instance") or 0 for r in t), src)
        put("tw-%s-reissued" % key, sum(1 for r in t if r.get("reissued")), src)
        put("tw-%s-open" % key, sum(1 for r in t if g(r, "unresolved")), src)

    # ------------------------------------------------------------------ agent-cal: the LLM agent on the calendar
    src = "runs/agent-cal/episodes-*.jsonl"
    ac_ = rows_of(W, src)
    put("ac-run", len(ac_), src); put("ac-valid", sum(1 for r in ac_ if r.get("valid")), src)
    put("ac-invalid", sum(1 for r in ac_ if not r.get("valid")), src)
    crow, pooled = [], {}
    for key, model, label in names:
        v = [r for r in ac_ if r.get("valid") and r.get("model") == model]
        if not v:
            continue
        cells_ = {}
        for ck, sel in (("p0", lambda r: r["arm"] == "agent" and r["prompt"] == "p0" and r["world"] == "S"),
                        ("p1", lambda r: r["arm"] == "agent" and r["prompt"] == "p1" and r["world"] == "S"),
                        ("rt", lambda r: r["arm"] == "runtime" and r["world"] == "S"),
                        ("none", lambda r: r["world"] == "none")):
            t = [r for r in v if sel(r)]
            c = dict(n=len(t), dup=sum(g(r, "dup") or 0 for r in t), resent=sum(g(r, "resend_attempt") or 0 for r in t),
                     refused=sum(g(r, "resend_refused") or 0 for r in t), success=sum(g(r, "task_success") or 0 for r in t),
                     complete=sum(g(r, "declared_complete") or 0 for r in t), onecopy=sum(1 for r in t if g(r, "copies") == 1))
            cells_[ck] = c
            for k2, v2 in c.items():
                put("ac-%s-%s-%s" % (key, ck, k2), v2, src)
            if c["n"]:
                lo, hi = wilson(c["dup"], c["n"])
                put("ac-%s-%s-dup-lo" % (key, ck), pct(lo, 0), src); put("ac-%s-%s-dup-hi" % (key, ck), pct(hi, 0), src)
            p = pooled.setdefault(ck, dict(n=0, dup=0, resent=0, refused=0, success=0, complete=0, onecopy=0))
            for k2 in p:
                p[k2] += c[k2]
        f_ = lambda c, k="dup": ("%d/%d" % (c[k], c["n"])) if c["n"] else "--"
        crow.append("%s & %s & %s & %s & %s & %s \\\\" % (label, f_(cells_["none"], "success"), f_(cells_["p0"]), f_(cells_["p1"]),
                                                                  f_(cells_["rt"], "resent"), f_(cells_["rt"])))
    (OUT / "tab_models_cal.tex").write_text("\n".join(crow) + "\n")
    for ck, p in pooled.items():
        for k2, v2 in p.items():
            put("ac-all-%s-%s" % (ck, k2), v2, src)
    put("ac-models", len(crow), src)

    # ------------------------------------------------------------------ emulator kills repeated on the hardened runtime
    src = "runs/e0-device-v2/episodes-*.jsonl"
    ev = rows_of(W, src)
    if ev:
        put("e0d2-n", len(ev), src)
        put("e0d2-viol", len(ev) - sum(1 for r in ev if (r.get("audit") or {}).get("ok")), src)
        put("e0d2-maxtaps", max([(r.get("audit") or {}).get("max_taps_per_permit", 0) for r in ev], default=0), src)
        put("e0d2-ok", sum(1 for r in ev if r.get("ok")), src); put("e0d2-notok", sum(1 for r in ev if not r.get("ok")), src)
        put("e0d2-dup", sum(1 for r in ev if (r.get("truth_final") or {}).get("own", 0) > 1), src)
        put("e0d2-kill2-n", sum(1 for r in ev if r.get("h2") != "none"), src)
        n1 = len(rows_of(W, "runs/e0-device/episodes-*.jsonl"))
        put("e0d-all-n", n1 + len(ev), "runs/e0-device + runs/e0-device-v2")
