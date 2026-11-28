#!/usr/bin/env python3
"""Numbers and tables of the reframed paper, generated from the result files. Nothing here is typed by hand.

  python3 paper/gen_macros.py [--out paper/source-work/generated-reframe]

Reads runtime/results/*.json, runs/{cert,eval,element-cert,element-eval}/summary.json (written by the analyze
scripts, which this script runs first) and runs/e0-device/episodes-*.jsonl. Writes macros.tex (\\Gx{key}),
macros.csv (key, value, source) and the table bodies tab_*.tex. A value that cannot be computed is left out, and
the paper then prints ??key?? for it.
"""
import argparse, glob, json, statistics, subprocess, sys
from pathlib import Path

W = Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser(); ap.add_argument("--out", default=str(W / "paper/source-work/generated-reframe"))
a = ap.parse_args()
OUT = Path(a.out); OUT.mkdir(parents=True, exist_ok=True)
M = {}                                   # key -> (value, source)


def put(key, value, source):
    if value is None:
        return
    M[key] = (str(value), source)


def num(x, nd=1):
    if x is None:
        return None
    s = ("%." + str(nd) + "f") % x
    return s


def thousands(n):
    return "{:,}".format(n).replace(",", "{,}")


def load(p):
    p = W / p
    return json.load(open(p)) if p.exists() else None


def lines(pattern):
    out = []
    for f in sorted(glob.glob(str(W / pattern))):
        out += [json.loads(l) for l in open(f) if l.strip()]
    return out


# ------------------------------------------------------------------ code size
def loc(*files):
    return sum(sum(1 for _ in open(W / f)) for f in files)


src = "wc -l on the listed files"
core = ["runtime/gx/store.py", "runtime/gx/gateway.py", "runtime/gx/policy.py", "runtime/gx/scheduler.py",
        "runtime/gx/certify.py", "runtime/gx/audit.py", "runtime/gx/adapter.py", "runtime/gx/events.py", "runtime/gx/__init__.py"]
put("loc-runtime", thousands(loc(*core)), src)
for k, f in [("store", "store"), ("gateway", "gateway"), ("policy", "policy"), ("scheduler", "scheduler"), ("certify", "certify"), ("audit", "audit")]:
    put("loc-" + k, loc("runtime/gx/%s.py" % f), src)
put("loc-other", loc("runtime/gx/adapter.py", "runtime/gx/events.py", "runtime/gx/__init__.py"), src)
put("loc-cal-adapter", loc("calendar/adapter.py"), src); put("loc-cal-rig", loc("calendar/rig.py"), src)
el = open(W / "element/campaign.py").read().split("\n")
i0 = next(i for i, l in enumerate(el) if l.startswith("class ElementAdapter")); i1 = next(i for i, l in enumerate(el) if i > i0 and l.startswith("def "))
put("loc-el-adapter", len([l for l in el[i0:i1] if l.strip()]), "non-blank lines of class ElementAdapter in element/campaign.py")
put("loc-el-driver", loc("element/element_driver.py"), src)

t = load("runtime/results/tests.json")
if t:
    put("tests-n", t["ran"], "runtime/results/tests.json")
o = load("runtime/results/overhead.json")
if o:
    for r in o["runs"]:
        suf = "-full" if r["fullfsync"] else ""
        put("ovh-pre-med" + suf, num(r["timing"]["before_tap"]["median_ms"], 2), "runtime/results/overhead.json")
        put("ovh-pre-p95" + suf, num(r["timing"]["before_tap"]["p95_ms"], 1), "runtime/results/overhead.json")
        if not r["fullfsync"]:
            put("ovh-bytes", thousands(int(round((r["bytes_per_effect_propose_dispatch"] + r["bytes_added_per_effect_by_8_readings_and_status"]) / 100.0) * 100)),
                "runtime/results/overhead.json")

# ------------------------------------------------------------------ E0 on the simulated app
e0 = load("runtime/results/e0.json")
s0 = "runtime/results/e0.json"
if e0:
    put("e0s-trials", thousands(e0["all_kill_trials"]["trials"]), s0)
    put("e0s-viol", e0["all_kill_trials"]["trials_with_violation"], s0)
    put("e0s-maxtaps", e0["all_kill_trials"]["max_taps_per_permit"], s0)
    put("e0s-single", e0["single"]["total"]["trials"], s0); put("e0s-double", thousands(e0["double"]["total"]["trials"]), s0)
    put("e0s-sigkill", e0["sigkill"]["total"]["trials"], s0); put("e0s-sigkill2", e0["sigkill_double"]["killed_twice"], s0)
    put("e0s-random", e0["untargeted"]["trials"], s0); put("e0s-random-effects", thousands(e0["untargeted"]["effects_total"]), s0)
    for part in ("single", "double", "sigkill", "sigkill_double", "untargeted"):
        v = e0[part]["total"]["trials_with_violation"] if "total" in e0[part] else e0[part]["trials_with_violation"]
        put("e0s-%s-viol" % part.replace("_", ""), v, s0)
    put("e0s-hooks", len(e0["hooks"]), s0); put("e0s-worlds", len(e0["worlds"]), s0)
    rp = e0["replan"]
    put("e0s-reword-n", rp["same_key_reworded"]["trials"], s0); put("e0s-reword-merged", rp["same_key_reworded"]["merged_by_rule_1"], s0)
    put("e0s-redo-n", rp["redo_on_consumed_permit"]["trials"], s0); put("e0s-redo-dispatched", rp["redo_on_consumed_permit"]["dispatched"], s0)
    put("e0s-newkey-n", rp["new_key_reformatted"]["trials"], s0); put("e0s-newkey-refused", rp["new_key_reformatted"]["suspected_same_rule_2"], s0)
    put("e0s-newkey-new", rp["new_key_reformatted"]["new_effect_rule_3"], s0); put("e0s-newkey-dup", rp["new_key_reformatted"]["new_effect_duplicates"], s0)
    il = e0["identical_legit"]
    put("e0s-twin-n", il["pairs_proposed_while_first_unresolved"], s0); put("e0s-twin-merged", il["wrong_merges_rule_2"], s0)
    put("e0s-twin-split", il["resolved_by_user_split"], s0); put("e0s-twin-fc", il["false_completion_after_split"], s0)
    put("e0s-twin-fc-n", len(il["rows"]) if isinstance(il.get("rows"), list) else None, s0)
    st = e0["stale_two_views"]
    put("e0s-stale-n", st["declared_shared"]["trials"], s0); put("e0s-stale-reissued", st["declared_shared"]["reissued"], s0)
    put("e0s-stale-ctl-dup", st["undeclared_control"]["dup"], s0); put("e0s-stale-ctl-n", st["undeclared_control"]["trials"], s0)
    nc = e0["negative_controls"]
    put("e0s-neg-n", nc["redo"]["trials"] + nc["tap_before_commit"]["trials"], s0)
    put("e0s-neg-caught", nc["redo"]["trials_with_violation"] + nc["tap_before_commit"]["trials_with_violation"], s0)
    put("e0s-unres", e0["not_confirmed_at_horizon"]["trials"], s0)
    # duplicates by reissue, per world, over the kill trials (the trial file has one row per trial)
    tr = lines("runtime/results/e0_trials.jsonl")
    kill = [x for x in tr if x.get("section") in ("single", "double", "sigkill") and x.get("gateway") == "gateway"]
    late = [x for x in kill if x.get("world") == "applies_late_beyond_wait"]
    other = [x for x in kill if x.get("world") != "applies_late_beyond_wait"]
    if late:
        put("e0s-late-n", thousands(len(late)), "runtime/results/e0_trials.jsonl"); put("e0s-late-dup", sum(1 for x in late if x.get("dup_by_controller_reissue")), "runtime/results/e0_trials.jsonl")
        put("e0s-other-n", thousands(len(other)), "runtime/results/e0_trials.jsonl"); put("e0s-other-dupreissue", sum(1 for x in other if x.get("dup_by_controller_reissue")), "runtime/results/e0_trials.jsonl")
        put("e0s-fc", sum(1 for x in kill if x.get("false_completion")), "runtime/results/e0_trials.jsonl")
idn = load("runtime/results/identity.json")
if idn:
    for key, arm in (("r1", "rule1_only_default_normaliser"), ("r12", "rules1+2_default_normaliser"), ("r12f", "rules1+2_field_aware_normaliser")):
        A = idn["arms"][arm]
        put("id-%s-split" % key, A["should_merge"]["wrong_split"], "runtime/results/identity.json"); put("id-%s-split-n" % key, A["should_merge"]["n"], "runtime/results/identity.json")
        put("id-%s-merge" % key, A["should_not_merge"]["wrong_merge"], "runtime/results/identity.json"); put("id-%s-merge-n" % key, A["should_not_merge"]["n"], "runtime/results/identity.json")
        put("id-%s-merge-silent" % key, A["should_not_merge"]["silent_wrong_merge_rule_1"], "runtime/results/identity.json")
        put("id-%s-merge-refused" % key, A["should_not_merge"]["refused_wrong_merge_rule_2"], "runtime/results/identity.json")
    put("id-n", thousands(idn["n_cases"]), "runtime/results/identity.json")

# ------------------------------------------------------------------ device campaigns
py = sys.executable
for stage, script, flag in (("cert", "calendar/analyze.py", ["--certify"]), ("eval", "calendar/analyze.py", []),
                            ("element-cert", "element/analyze.py", ["--certify"]), ("element-eval", "element/analyze.py", [])):
    if glob.glob(str(W / "runs" / stage / "episodes-*.jsonl")):
        subprocess.run([py, str(W / script), str(W / "runs" / stage)] + flag, capture_output=True, text=True, cwd=str(W))

ARMS = [("native", "Redo after restart", "none"), ("local", "Runtime, reads", "local"), ("passive", "Runtime, reads", "remote"),
        ("active_fixed", "Runtime, active, fixed", "remote"), ("active_event", "Runtime, active, events", "remote")]


def cells(prefix, S, worlds):
    src = "runs/%s/summary.json" % prefix[1]
    for arm, A in S["arms"].items():
        for scope, c in [("all", A)] + list(A["by_world"].items()):
            k = "%s-%s-%s-" % (prefix[0], arm.replace("_", ""), scope.lower())
            for f in ("n", "confirmed", "correct_autonomous", "unresolved", "dup", "false_completion", "reissued", "goal_met_at_horizon"):
                if f in c:
                    put(k + f.replace("_", ""), c[f], src)
            put(k + "tmed", num(c.get("t_resolved_median"), 0), src); put(k + "tp90", num(c.get("t_resolved_p90"), 0), src)
            put(k + "tmax", num(c.get("t_resolved_max"), 0), src)
            put(k + "acq", num(c.get("acquisitions_mean"), 1), src); put(k + "launch", num(c.get("launches_mean"), 1), src)
            put(k + "wake", num(c.get("wakeups_mean"), 1), src)
            if scope == "all":
                put(k + "auditok", c.get("audit_ok"), src); put(k + "auditn", c.get("audit_n"), src); put(k + "maxtaps", c.get("max_taps_per_permit"), src)
                put(k + "afterrestart", c.get("dispatches_after_restart"), src)
                rp = c.get("replan") or {}
                put(k + "reword", sum(v for kk, v in rp.items() if kk.startswith("reword:")), src)
                put(k + "reword-same", sum(v for kk, v in rp.items() if kk.startswith("reword:same_effect:False")), src)
                put(k + "newkey", sum(v for kk, v in rp.items() if kk.startswith("newkey:")), src)
                put(k + "newkey-refused", sum(v for kk, v in rp.items() if kk.startswith("newkey:suspected_same:False")), src)
    put("%s-episodes" % prefix[0], S["episodes"], src); put("%s-invalid" % prefix[0], len(S["invalid"]), src)
    for arm, c in (S.get("certificates") or {}).items():
        k = "%s-cert-%s-" % (prefix[0], arm.replace("_", ""))
        put(k + "pass", "passes" if c["pass"] else "fails", src)
        for cell in c["cells"]:
            kk = k + ("dup" if cell["loss"] == "dup" else "fc")
            put(kk + "-fail", cell["failures"], src); put(kk + "-n", cell["n"], src); put(kk + "-ub", num(100 * cell["upper_bound"], 1), src)


SUM = {}
for tag, stage in (("cc", "cert"), ("ce", "eval"), ("ec", "element-cert"), ("ee", "element-eval")):
    S = load("runs/%s/summary.json" % stage)
    if S:
        SUM[tag] = S
        cells((tag, stage), S, None)


def g(key, default="--"):
    return M[key][0] if key in M else default


# calendar evaluation table (table*)
if "ce" in SUM:
    rows = []
    for arm, label, goal in ARMS:
        a_ = arm.replace("_", "")
        if g("ce-%s-all-n" % a_, None) is None:
            continue
        cols = [label, goal]
        for w in ("w0", "w1", "w2"):
            n = g("ce-%s-%s-n" % (a_, w))
            auto = "--" if arm == "native" else "%s/%s" % (g("ce-%s-%s-correctautonomous" % (a_, w)), n)
            cols += [auto, "%s/%s" % (g("ce-%s-%s-dup" % (a_, w)), n), g("ce-%s-%s-tmed" % (a_, w))]
        cols += [g("ce-%s-all-falsecompletion" % a_) if arm != "native" else "--", g("ce-%s-all-unresolved" % a_) if arm != "native" else "--",
                 g("ce-%s-all-acq" % a_)]
        rows.append((r"\oursrow " if arm == "active_event" else "") + " & ".join(cols) + r" \\")
    (OUT / "tab_cal.tex").write_text("\n".join(rows) + "\n")
# Element table
if "ee" in SUM:
    rows = []
    for arm, label in (("native", "Redo"), ("runtime", "Runtime")):
        for w, wl in (("w0", "W0, not sent"), ("w1", "W1, reply lost"), ("w1d", "W1d, held")):
            n = g("ee-%s-%s-n" % (arm, w), None)
            if n is None:
                continue
            auto = "--" if arm == "native" else "%s/%s" % (g("ee-%s-%s-correctautonomous" % (arm, w)), n)
            rows.append((r"\oursrow " if arm == "runtime" else "") + " & ".join([label, wl, auto, "%s/%s" % (g("ee-%s-%s-dup" % (arm, w)), n),
                                                                                g("ee-%s-%s-tmed" % (arm, w)), g("ee-%s-%s-acq" % (arm, w))]) + r" \\")
    (OUT / "tab_element.tex").write_text("\n".join(rows) + "\n")
# certificates
rows = []
for tag, arm, label in (("cc", "local", "Calendar, local goal"), ("cc", "activeevent", "Calendar, remote goal"), ("ec", "runtime", "Element, remote goal")):
    k = "%s-cert-%s-" % (tag, arm)
    if k + "pass" in M:
        rows.append(" & ".join([label, g(k + "dup-n"), g(k + "dup-fail"), g(k + "fc-fail"), g(k + "dup-ub") + r"\%",
                                "Yes" if g(k + "pass") == "passes" else "No"]) + r" \\")
(OUT / "tab_cert.tex").write_text("\n".join(rows) + "\n")

# ------------------------------------------------------------------ E0 on the device
e0d = lines("runs/e0-device/episodes-*.jsonl")
if e0d:
    sd = "runs/e0-device/episodes-*.jsonl"
    put("e0d-n", len(e0d), sd); put("e0d-ok", sum(1 for r in e0d if r.get("ok")), sd)
    put("e0d-kill1", sum(1 for r in e0d if r.get("phase1_returncode") == -9), sd)
    put("e0d-kill2", sum(1 for r in e0d if r.get("phase2_returncode") == -9), sd)
    put("e0d-kill2-n", sum(1 for r in e0d if r.get("h2") != "none"), sd)
    put("e0d-audit", sum(1 for r in e0d if (r.get("audit") or {}).get("ok")), sd)
    put("e0d-onecopy", sum(1 for r in e0d if (r.get("truth_final") or {}).get("own") == 1), sd)
    put("e0d-maxtaps", max([(r.get("audit") or {}).get("max_taps_per_permit", 0) for r in e0d], default=0), sd)
    put("e0d-confirmed", sum(1 for r in e0d if r.get("effects") and r["effects"][0]["status"] == "CONFIRMED"), sd)
    put("e0d-notok", sum(1 for r in e0d if not r.get("ok")), sd)
    put("e0d-notok-zero", sum(1 for r in e0d if not r.get("ok") and (r.get("truth_final") or {}).get("own") == 0 and (r.get("audit") or {}).get("ok")
                              and r.get("effects") and r["effects"][0]["status"] == "UNRESOLVED"), sd + " (not ok: no event, audit clean, effect UNRESOLVED)")

# all device episodes together (for the abstract)
tot = sum(SUM[t]["episodes"] for t in SUM) + len(e0d)
if tot:
    put("dev-episodes", tot, "sum of the device stages above")
rt_eps = 0; rt_dup = 0; rt_fc = 0; rt_after = 0
for tag in SUM:
    for arm, A in SUM[tag]["arms"].items():
        if arm != "native":
            rt_eps += A["n"]; rt_dup += A["dup"]; rt_fc += A["false_completion"]; rt_after += A.get("dispatches_after_restart", 0)
if rt_eps:
    put("dev-rt-n", rt_eps, "runtime arms, certification and evaluation stages"); put("dev-rt-dup", rt_dup, "same"); put("dev-rt-fc", rt_fc, "same")
    tot_ = dict(reword=0, same=0, newkey=0, refused=0, audit=0)
    for tag in SUM:
        for arm, A in SUM[tag]["arms"].items():
            if arm == "native":
                continue
            rp = A.get("replan") or {}
            tot_["reword"] += sum(v for k, v in rp.items() if k.startswith("reword:")); tot_["same"] += sum(v for k, v in rp.items() if k.startswith("reword:same_effect:False"))
            tot_["newkey"] += sum(v for k, v in rp.items() if k.startswith("newkey:")); tot_["refused"] += sum(v for k, v in rp.items() if k.startswith("newkey:suspected_same:False"))
            tot_["audit"] += A.get("audit_ok", 0)
    sA = "runtime arms, certification and evaluation stages"
    put("dev-reword", tot_["reword"], sA); put("dev-reword-same", tot_["same"], sA); put("dev-newkey", tot_["newkey"], sA)
    put("dev-newkey-refused", tot_["refused"], sA); put("dev-audit-ok", tot_["audit"], sA)
if "ce" in SUM:
    R = [A for arm, A in SUM["ce"]["arms"].items() if arm != "native"]
    put("ce-rt-n", sum(A["n"] for A in R), "runs/eval/summary.json"); put("ce-rt-dup", sum(A["dup"] for A in R), "runs/eval/summary.json")
    put("ce-rt-fc", sum(A["false_completion"] for A in R), "runs/eval/summary.json"); put("ce-rt-unres", sum(A["unresolved"] for A in R), "runs/eval/summary.json")
if e0d:
    put("e0d-viol", len(e0d) - sum(1 for r in e0d if (r.get("audit") or {}).get("ok")), "runs/e0-device/episodes-*.jsonl")

# evaluation-stage totals over both apps (abstract and introduction)
nd = nn = ra = rn = rd = rf = ru = 0
for tag, applied in (("ce", ("W1", "W2")), ("ee", ("W1", "W1d"))):
    if tag not in SUM:
        continue
    for arm, A in SUM[tag]["arms"].items():
        if arm == "native":
            for w in applied:
                c = A["by_world"].get(w) or {}
                nd += c.get("dup", 0); nn += c.get("n", 0)
        else:
            ra += A["correct_autonomous"]; rn += A["n"]; rd += A["dup"]; rf += A["false_completion"]; ru += A["unresolved"]
sE = "evaluation stages, calendar and Element"
if nn:
    put("ev-native-applied-dup", nd, sE); put("ev-native-applied-n", nn, sE)
if rn:
    put("ev-rt-auto", ra, sE); put("ev-rt-n", rn, sE); put("ev-rt-dup", rd, sE); put("ev-rt-fc", rf, sE); put("ev-rt-unres", ru, sE)

# ------------------------------------------------------------------ H2 and H3 comparisons (calendar evaluation)
import math, random


def fisher_two_sided(a, b, c, d):
    """2x2 table [[a, b], [c, d]]; sum of the probabilities of all tables no more likely than the observed one."""
    n1, n2, k = a + b, c + d, a + c
    def pr(x):
        return math.comb(n1, x) * math.comb(n2, k - x) / math.comb(n1 + n2, k)
    p0 = pr(a)
    return min(1.0, sum(pr(x) for x in range(max(0, k - n2), min(k, n1) + 1) if pr(x) <= p0 * (1 + 1e-9)))


def wilson(k, n, z=1.959964):
    if not n:
        return None
    ph = k / n; d = 1 + z * z / n
    c = (ph + z * z / (2 * n)) / d; h = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def fmt_p(p):
    """With its relation sign, for use as $p\\Gx{...}$."""
    return "<0.001" if p < 0.001 else ("=%.3f" % p)


EV = [r for r in lines("runs/eval/episodes-*.jsonl") if r.get("valid") and "graded" in r and (r.get("episode_host_sleep_s") or 0) <= 1.0]
by = {}
for r in EV:
    by.setdefault(r["arm"], []).append(r)
sH = "runs/eval/episodes-*.jsonl"
if "passive" in by and "active_fixed" in by:
    P, A = by["passive"], by["active_fixed"]
    pa, aa = sum(1 for r in P if r["graded"]["correct_autonomous"]), sum(1 for r in A if r["graded"]["correct_autonomous"])
    put("h2-fisher-p", fmt_p(fisher_two_sided(pa, len(P) - pa, aa, len(A) - aa)), sH + " (Fisher exact, two-sided, passive vs active_fixed)")
    for key, k, n in (("passive", pa, len(P)), ("active", aa, len(A))):
        lo, hi = wilson(k, n)
        put("h2-%s-pct" % key, num(100.0 * k / n, 0), sH); put("h2-%s-lo" % key, num(100 * lo, 0), sH + " (Wilson 95%)"); put("h2-%s-hi" % key, num(100 * hi, 0), sH + " (Wilson 95%)")
    # latency where both arms resolve: per world medians are in the table; here the median over resolved effects
    for key, X in (("passive", P), ("active", A)):
        ts = [r["t_resolved"] for r in X if r["graded"]["correct_autonomous"] and r.get("t_resolved") is not None]
        put("h2-%s-tmed" % key, num(statistics.median(ts), 0) if ts else None, sH)


def strat_perm(X, Y, field, seed=20261125, reps=20000):
    """Difference of world-weighted means (X minus Y) with a permutation test and a bootstrap interval, both within worlds."""
    rng = random.Random(seed)
    worlds = sorted(set(r["world"] for r in X + Y))
    cells = [([r[field] for r in X if r["world"] == w], [r[field] for r in Y if r["world"] == w]) for w in worlds]
    cells = [(x, y) for x, y in cells if x and y]
    wts = [len(x) + len(y) for x, y in cells]
    def stat(cs):
        return sum(w * (statistics.mean(x) - statistics.mean(y)) for w, (x, y) in zip(wts, cs)) / sum(wts)
    obs = stat(cells); ge = 0; boots = []
    for _ in range(reps):
        cs = []
        for x, y in cells:
            pool = x + y; rng.shuffle(pool); cs.append((pool[:len(x)], pool[len(x):]))
        if abs(stat(cs)) >= abs(obs) - 1e-12:
            ge += 1
    for _ in range(5000):
        boots.append(stat([([rng.choice(x) for _ in x], [rng.choice(y) for _ in y]) for x, y in cells]))
    boots.sort()
    return obs, (ge + 1) / (reps + 1), boots[int(0.025 * len(boots))], boots[int(0.975 * len(boots)) - 1]


if "active_fixed" in by and "active_event" in by:
    F, E = by["active_fixed"], by["active_event"]
    for field, key, nd in (("acquisitions", "reads", 2), ("t_resolved", "lat", 1), ("launches", "launch", 2)):
        Fx = [r for r in F if r.get(field) is not None]; Ex = [r for r in E if r.get(field) is not None]
        d, pv, lo, hi = strat_perm(Fx, Ex, field)
        srcp = sH + " (fixed minus event, world-stratified; permutation test 20,000 draws; bootstrap 95%)"
        put("h3-%s-diff" % key, num(d, nd), srcp); put("h3-%s-p" % key, fmt_p(pv), srcp); put("h3-%s-lo" % key, num(lo, nd), srcp); put("h3-%s-hi" % key, num(hi, nd), srcp)
    put("h3-fixed-auto", sum(1 for r in F if r["graded"]["correct_autonomous"]), sH); put("h3-fixed-n", len(F), sH)
    put("h3-event-auto", sum(1 for r in E if r["graded"]["correct_autonomous"]), sH); put("h3-event-n", len(E), sH)
    for key, X in (("fixed", F), ("event", E)):
        put("h3-%s-wake" % key, num(statistics.mean([(r.get("scheduler") or {}).get("wakeups", 0) for r in X]), 1), sH)
        put("h3-%s-checks" % key, num(statistics.mean([(r.get("scheduler") or {}).get("checks", 0) for r in X]), 1), sH)
        put("h3-%s-sched-share" % key, num(100.0 * sum(1 for r in X if (r.get("scheduler") or {}).get("wakeups", 0) > 0) / len(X), 0), sH)
        put("h3-%s-reads" % key, num(statistics.mean([r["acquisitions"] for r in X]), 1), sH)

# ------------------------------------------------------------------ appendix tables
def esc(x):
    return str(x).replace("_", r"\_")


# every arm and world, with the tail of the latency and the scheduler's counters
rows = []
for tag, stage, title in (("cc", "cert", "Calendar, certification stage"), ("ce", "eval", "Calendar, evaluation stage"),
                          ("ec", "element-cert", "Element, certification stage"), ("ee", "element-eval", "Element, evaluation stage")):
    if tag not in SUM:
        continue
    rows.append(r"\tgroup{11}{%s}" % title)
    for arm, A in SUM[tag]["arms"].items():
        for w, c in A["by_world"].items():
            if not c["n"]:
                continue
            f = lambda k, nd=0: ("--" if c.get(k) is None else (("%%.%df" % nd) % c[k] if isinstance(c[k], float) else str(c[k])))
            rows.append(" & ".join([r"\texttt{%s}" % esc(arm), w, str(c["n"]), str(c["confirmed"]), str(c["correct_autonomous"]), str(c["unresolved"]), str(c["dup"]),
                                    str(c["false_completion"]), f("t_resolved_median"), f("t_resolved_p90"), f("acquisitions_mean", 1)]) + r" \\")
(OUT / "tab_full.tex").write_text("\n".join(rows) + "\n")
if idn:
    A1, A2 = idn["arms"]["rule1_only_default_normaliser"]["per_category"], idn["arms"]["rules1+2_default_normaliser"]["per_category"]
    rows = []
    for truth, title in (("merge", "Replans of the base effect (wrong if split)"), ("distinct", "Distinct effects (wrong if merged)")):
        rows.append(r"\tgroup{3}{%s}" % title)
        for cat in sorted(A1):
            if A1[cat]["truth"] != truth:
                continue
            k = "wrong_split" if truth == "merge" else "wrong_merge"
            name = cat.replace("replan_", "").replace("distinct_", "").replace("_", " ")
            rows.append("%s & %d & %d \\\\" % (name, A1[cat][k], A2[cat][k]))
    (OUT / "tab_identity.tex").write_text("\n".join(rows) + "\n")
inv = []
for tag, stage in (("cc", "cert"), ("ce", "eval"), ("ec", "element-cert"), ("ee", "element-eval")):
    for x in (SUM.get(tag) or {}).get("invalid", []):
        inv.append(r"\item \texttt{%s}: %s" % (esc(x["id"]), esc(x.get("reason") or "no reason recorded")[:140]))
(OUT / "invalid.tex").write_text(("\\begin{itemize}[leftmargin=*,topsep=1pt,itemsep=0pt]\n" + "\n".join(inv) + "\n\\end{itemize}\n") if inv else "No device episode was invalid.\n")
fp = load("runs/FROZEN-POLICIES.json")
if fp:
    for k, v in fp.items():
        if isinstance(v, dict) and v.get("hash"):
            put("pol-%s-hash" % k, r"\texttt{%s}" % v["hash"][:12], "runs/FROZEN-POLICIES.json")

# ------------------------------------------------------------------ runtime v2 (hardening after the reviews; simulation and a guest power cut)
v2 = load("runtime-v2/results/summary_v2.json")
if v2:
    import re as _re
    for k, v in v2.items():
        key = "v2-" + _re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-")
        if isinstance(v, bool):
            v = "yes" if v else "no"
        elif isinstance(v, int) and abs(v) >= 1000:
            v = thousands(v)
        elif isinstance(v, float):
            v = ("%.3f" % v).rstrip("0").rstrip(".")
        put(key, str(v).replace("_", r"\_"), "runtime-v2/results/summary_v2.json")

if v2:
    put("v2-e0-lifecycle-trials", thousands(sum(v2[k] for k in ("e0_lifecycle_single_trials", "e0_lifecycle_double_trials", "e0_lifecycle_sigkill_trials", "e0_lifecycle_sigkill_double_trials"))), "runtime-v2/results/summary_v2.json (sum of the four lifecycle parts)")
    put("v2-e0-lifecycle-viol", sum(v2[k + "_with_violation"] for k in ("e0_lifecycle_single_trials", "e0_lifecycle_double_trials", "e0_lifecycle_sigkill_trials", "e0_lifecycle_sigkill_double_trials")), "same")
    put("v2-e0-random-viol", sum(v2["e0_violations_random_time_" + i] for i in ("I1", "I2", "I3", "I4", "I5", "SM", "EX")), "runtime-v2/results/summary_v2.json")
    if "rule2c_e0_kill_trials" in v2:
        put("v2-rule2c-e0-user-separates-trials", sum(v2["rule2c_e0_%s_user_separates_trials" % w] for w in ("applied_reply_lost", "clean", "not_applied")), "runtime-v2/results/summary_v2.json (sum over worlds)")
        put("v2-rule2c-window-s-int", int(v2["rule2c_window_s"]), "runtime-v2/results/summary_v2.json")
        put("v2-rule2c-off-e0-rerun-kill-trials-fmt", thousands(v2["rule2c_off_e0_rerun_kill_trials"]), "runtime-v2/results/summary_v2.json")
    put("v2-loc-runtime", thousands(loc(*[f.replace("runtime/", "runtime-v2/") for f in core])), "wc -l on the same modules of runtime-v2")

# ------------------------------------------------------------------ campaign 2 (calendar): acquisition, baselines, per-world certificates
def stage2(stage, prefix, certify=False):
    d = W / "runs" / stage
    if not d.exists() or not list(d.glob("episodes-*.jsonl")):
        return None, []
    subprocess.run([sys.executable, str(W / "calendar/analyze2.py"), str(d)] + (["--certify"] if certify else []), capture_output=True, text=True, cwd=str(W))
    S_ = load("runs/%s/summary.json" % stage)
    if not S_:
        return None, []
    src = "runs/%s/summary.json" % stage
    put(prefix + "-episodes", S_["episodes"], src); put(prefix + "-invalid", len(S_["invalid"]), src)
    for arm, A in S_["arms"].items():
        for wname, c in [("all", A)] + list(A.get("by_world", {}).items()):
            if not c.get("n"):
                continue
            k0 = "%s-%s-%s" % (prefix, arm.replace("_", ""), wname.lower())
            for f in ("n", "confirmed", "correct_autonomous", "unresolved", "dup", "false_completion", "reissued", "goal_met_at_horizon",
                      "goal_met_settled", "claimed_done", "server_at_horizon", "audit_ok", "audit_n"):
                if c.get(f) is not None:
                    put(k0 + "-" + f.replace("_", ""), c[f], src)
            for f, nd in (("t_resolved_median", 0), ("t_resolved_p90", 0), ("t_server_median", 0), ("acquisitions_mean", 1), ("launches_mean", 1)):
                if c.get(f) is not None:
                    put(k0 + "-" + f.replace("_", ""), num(c[f], nd), src)
            if c.get("n"):
                for f in ("correct_autonomous", "dup"):
                    w_ = wilson(c.get(f, 0), c["n"])
                    put(k0 + "-" + f.replace("_", "") + "-lo", num(100 * w_[0], 0), src + " (Wilson 95%)"); put(k0 + "-" + f.replace("_", "") + "-hi", num(100 * w_[1], 0), src + " (Wilson 95%)")
    eps = [r for r in lines("runs/%s/episodes-*.jsonl" % stage) if r.get("valid") and "graded" in r and (r.get("episode_host_sleep_s") or 0) <= 1.0]
    return S_, eps


AQ, AQE = stage2("acq", "aq")
if AQ:
    srcq = "runs/acq/episodes-*.jsonl"
    arms_ = {a: [r for r in AQE if r["arm"] == a] for a in ("passive", "refresh", "active_fixed")}
    put("aq-horizon", num(max(r["horizon"] for r in AQE), 0), srcq)
    # confirmed by 120 s (the horizon of the first evaluation) and by the stage's own horizon
    by120 = {a: sum(1 for r in X if r["status"] == "CONFIRMED" and r.get("t_resolved") is not None and r["t_resolved"] <= 120.0) for a, X in arms_.items()}
    for a, X in arms_.items():
        k0 = "aq-" + a.replace("_", "")
        put(k0 + "-by120", by120[a], srcq + " (CONFIRMED with t_resolved <= 120 s)")
        lo, hi = wilson(by120[a], len(X)); put(k0 + "-by120-lo", num(100 * lo, 0), srcq + " (Wilson 95%)"); put(k0 + "-by120-hi", num(100 * hi, 0), srcq + " (Wilson 95%)")
    for a, b, tag in (("passive", "refresh", "pas-ref"), ("passive", "active_fixed", "pas-act"), ("refresh", "active_fixed", "ref-act")):
        na, nb = len(arms_[a]), len(arms_[b])
        put("aq-p120-" + tag, fmt_p(fisher_two_sided(by120[a], na - by120[a], by120[b], nb - by120[b])), srcq + " (Fisher exact, two-sided, confirmed by 120 s)")
        Xa = [r for r in arms_[a] if r.get("t_resolved") is not None and r["status"] == "CONFIRMED"]
        Xb = [r for r in arms_[b] if r.get("t_resolved") is not None and r["status"] == "CONFIRMED"]
        d, pv, lo, hi = strat_perm(Xa, Xb, "t_resolved")
        sp = srcq + " (%s minus %s, confirmed effects, world-stratified; permutation 20,000 draws; bootstrap 95%%)" % (a, b)
        put("aq-tdiff-" + tag, num(d, 1), sp); put("aq-tdiff-%s-p" % tag, fmt_p(pv), sp); put("aq-tdiff-%s-lo" % tag, num(lo, 1), sp); put("aq-tdiff-%s-hi" % tag, num(hi, 1), sp)
    # time from restart until the server first held the event, for effects not on the server at restart
    ts = [r["t_server_first"] for r in AQE if r.get("t_server_first") is not None and r["world"] != "W1"]
    put("aq-tserver-med-w0w2", num(statistics.median(ts), 0) if ts else None, srcq + " (t_server_first, worlds W0 and W2)")
    with open(OUT / "fig_acq_data.tex", "w") as f:
        f.write("% generated by paper/gen_macros.py from runs/acq/episodes-*.jsonl: empirical CDF of t_resolved over all valid episodes of the arm\n")
        for a, X in arms_.items():
            ts = sorted(r["t_resolved"] for r in X if r["status"] == "CONFIRMED" and r.get("t_resolved") is not None)
            pts = ["(0,0)"] + ["(%.1f,%.4f)" % (t, (i + 1) / len(X)) for i, t in enumerate(ts)] + ["(%.0f,%.4f)" % (max(r["horizon"] for r in X), len(ts) / len(X))]
            f.write("\\def\\Acq%s{%s}\n" % ({"passive": "Passive", "refresh": "Refresh", "active_fixed": "Active"}[a], " ".join(pts)))
BS, BSE = stage2("base", "bs")
C2, C2E = stage2("cert2", "c2", certify=True)
if C2 and C2.get("certificates"):
    for arm, c in C2["certificates"].items():
        k0 = "c2-cert-" + arm.replace("_", "")
        put(k0 + "-pass", "yes" if c["pass"] else "no", "runs/cert2/summary.json")
        for x in c["cells"]:
            kk = "%s-%s-%s" % (k0, str(x.get("context", x.get("world", "all"))).lower(), x["loss"].replace("_", ""))
            put(kk + "-fail", x["failures"], "runs/cert2/summary.json"); put(kk + "-n", x["n"], "runs/cert2/summary.json")
            put(kk + "-ub", num(100 * x["upper_bound"], 1), "runs/cert2/summary.json")

    # per-world certificate table (appendix) and its summary numbers
    rows_ = []; LBL = {"local": "Local", "active_event": "Remote"}
    for arm in ("local", "active_event"):
        c = C2["certificates"].get(arm)
        if not c:
            continue
        k0 = "c2-cert-" + arm.replace("_", "")
        ns, ubs, fails = [], [], 0
        for wn in c["contexts"]:
            cs = {x["loss"]: x for x in c["cells"] if x["context"] == wn}
            A = C2["arms"][arm]["by_world"].get(wn, {})
            ub = max(x["upper_bound"] for x in cs.values()); n = cs["dup"]["n"]
            ns.append(n); ubs.append(ub); fails += sum(x["failures"] for x in cs.values())
            rows_.append("%s & %s & %d & %d & %d & %d & %d & %.1f\\%% \\\\" % (LBL[arm], wn, n, A.get("correct_autonomous", 0), A.get("unresolved", 0),
                                                                        cs["dup"]["failures"], cs["false_completion"]["failures"], 100 * ub))
        src2 = "runs/cert2/summary.json (certificate of the arm)"
        put(k0 + "-worlds", len(c["contexts"]), src2); put(k0 + "-n-min", min(ns), src2); put(k0 + "-n-max", max(ns), src2)
        put(k0 + "-n-total", sum(ns), src2); put(k0 + "-ub-max", num(100 * max(ubs), 1), src2); put(k0 + "-ub-min", num(100 * min(ubs), 1), src2)
        put(k0 + "-fail-total", fails, src2); put(k0 + "-tests", c["tests"], src2)
        A = C2["arms"][arm]
        put(k0 + "-auto-total", A.get("correct_autonomous", 0), src2); put(k0 + "-open-total", A.get("unresolved", 0), src2)
    # Element per-world certification (runs/element-cert2): same table, one policy, three worlds
    E2 = load("runs/element-cert2/summary.json")
    if E2 and E2.get("per_world"):
        PW = E2["per_world"]; srcE = "runs/element-cert2/summary.json (per_world)"
        ns, ubs, fails = [], [], 0
        for wn, A in PW["by_world"].items():
            cs = {x["loss"]: x for x in PW["cells"] if x["world"] == wn}
            ub = max(x["upper_bound_split"] for x in cs.values()); n = cs["dup"]["n"]
            ns.append(n); ubs.append(ub); fails += sum(x["failures"] for x in cs.values())
            rows_.append("Element & %s & %d & %d & %d & %d & %d & %.1f\\%% \\\\" % (wn, n, A["correct_autonomous"], n - A["confirmed"],
                                                                         cs["dup"]["failures"], cs["false_completion"]["failures"], 100 * ub))
            for f in ("attempted", "valid", "invalid", "confirmed", "correct_autonomous", "dup", "false_completion", "reissued", "audit_ok"):
                put("e2-%s-%s" % (wn.lower(), f.replace("_", "")), A[f], srcE)
            put("e2-%s-ub" % wn.lower(), num(100 * ub, 1), srcE)
        put("e2-worlds", len(ns), srcE); put("e2-n-min", min(ns), srcE); put("e2-n-max", max(ns), srcE); put("e2-n-total", sum(ns), srcE)
        put("e2-ub-max", num(100 * max(ubs), 1), srcE); put("e2-fail-total", fails, srcE); put("e2-tests", PW["tests"], srcE)
        put("e2-episodes", PW["episodes_attempted"], srcE); put("e2-invalid", len(PW["invalid"]), srcE)
        put("e2-pass", "yes" if all(x["pass_split"] for x in PW["cells"]) else "no", srcE)
        put("e2-policy", PW["policy_hash"][0][:12], srcE)
        put("e2-reissued-total", sum(A["reissued"] for A in PW["by_world"].values()), srcE)
        put("e2-confirmed-total", sum(A["confirmed"] for A in PW["by_world"].values()), srcE)
    (OUT / "tab_cert2.tex").write_text("\n".join(rows_) + "\n")
    put("c2-planned", 7 * 54 + 4 * 49, "calendar/campaign2.py (stage cert2 plan: 54 per world for active_event, 49 for local)")

# ------------------------------------------------------------------ third campaign (26 and 27 November): pooled per-world
# certification, late-commit worlds on the device, scripted user path. All from runs/summary3.json (calendar/analyze3.py).
subprocess.run([sys.executable, str(W / "calendar/analyze3.py")], capture_output=True, text=True)
S3 = load("runs/summary3.json")
if S3:
    src3 = "runs/summary3.json (calendar/analyze3.py)"
    rows3, LBL3 = [], {"local": "Local", "remote": "Remote", "element": "Element"}
    tot = dict(np=0, n2=0, fail=0, sched2=0, inv2=0)
    ubs_all, complete_all = [], True
    for pol in ("local", "remote", "element"):
        P = S3["policies"].get(pol)
        if not P:
            continue
        k0 = "c3-" + pol
        put(k0 + "-worlds", len(P["worlds"]), src3); put(k0 + "-tests", P["tests"], src3)
        for key, tag in (("stage1", "1"), ("stage2", "2"), ("pooled", "p")):
            X = P[key]
            put("%s-n%s-min" % (k0, tag), X["n_min"], src3); put("%s-n%s-max" % (k0, tag), X["n_max"], src3)
            put("%s-n%s-total" % (k0, tag), X["n_total"], src3); put("%s-fail%s" % (k0, tag), X["failures"], src3)
            put("%s-sched%s" % (k0, tag), X["scheduled"], src3); put("%s-invalid%s" % (k0, tag), X["invalid"], src3)
            put("%s-auto%s" % (k0, tag), X["correct_autonomous"], src3); put("%s-open%s" % (k0, tag), X["unresolved"], src3)
            put("%s-reissued%s" % (k0, tag), X["reissued"], src3); put("%s-audit%s" % (k0, tag), X["audit_ok"], src3)
            if X["bound_max"] is not None:
                put("%s-ub%s-max" % (k0, tag), num(100 * X["bound_max"], 1), src3)
        has2 = P["stage2"]["n_total"] > 0
        put(k0 + "-extended", "yes" if has2 else "no", src3)
        put(k0 + "-pass5", "yes" if P["pooled"]["pass_target"] else "no", src3)
        complete_all = complete_all and has2
        tot["np"] += P["pooled"]["n_total"]; tot["n2"] += P["stage2"]["n_total"]; tot["fail"] += P["pooled"]["failures"]
        tot["sched2"] += P["stage2"]["scheduled"]; tot["inv2"] += P["stage2"]["invalid"]
        ubs_all.append(P["pooled"]["bound_max"])
        for wn in P["worlds"]:
            c = P["by_world"][wn]["pooled"]; c2_ = P["by_world"][wn]["stage2"]
            kk = "%s-%s" % (k0, wn.lower())
            put(kk + "-np", c["n"], src3); put(kk + "-n2", c2_["n"], src3); put(kk + "-auto", c["correct_autonomous"], src3)
            put(kk + "-open", c["unresolved"], src3); put(kk + "-dup", c["dup"], src3); put(kk + "-fc", c["false_completion"], src3)
            put(kk + "-reissued", c["reissued"], src3)
            if c["bound"] is not None:
                put(kk + "-ubp", num(100 * c["bound"], 1), src3)
            rows3.append("%s & %s & %d & %d & %d & %d & %d & %.1f\\%% \\\\" % (LBL3[pol], wn, c["n"], c["correct_autonomous"], c["unresolved"],
                                                                         c["dup"], c["false_completion"], 100 * c["bound"]))
    put("c3-all-np-total", "{:,}".format(tot["np"]), src3); put("c3-all-n2-total", tot["n2"], src3); put("c3-all-fail", tot["fail"], src3)
    put("c3-all-sched2", tot["sched2"], src3); put("c3-all-invalid2", tot["inv2"], src3)
    put("c3-cal-n2-total", S3["policies"]["remote"]["stage2"]["n_total"] + S3["policies"]["local"]["stage2"]["n_total"], src3)
    put("c3-cal-sched2", S3["policies"]["remote"]["stage2"]["scheduled"] + S3["policies"]["local"]["stage2"]["scheduled"], src3)
    put("c3-cal-invalid2", S3["policies"]["remote"]["stage2"]["invalid"] + S3["policies"]["local"]["stage2"]["invalid"], src3)
    if all(u is not None for u in ubs_all):
        put("c3-all-ubp-max", num(100 * max(ubs_all), 1), src3)
    put("c3-all-extended", "yes" if complete_all else "no", src3)
    put("c3-target", "%d" % round(100 * S3["target"]), src3)
    for pol, n2 in (("remote", 58), ("local", 52), ("element", 45)):
        put("c3-%s-plan2" % pol, n2, "runs/CERT3-PLAN.md and calendar/campaign3.py (CERT3), element-cert3/cert3_campaign.py")
    (OUT / "tab_cert3.tex").write_text("\n".join(rows3) + "\n")

    # late-commit worlds
    L = S3.get("late") or {}
    FIELDS = (("n", "n"), ("confirmed", "confirmed"), ("correct_autonomous", "auto"), ("unresolved", "open"), ("dup", "dup"),
              ("false_completion", "fc"), ("reissued", "reissued"), ("audit_ok", "audit"), ("restarts_on_adapter_error", "restarts"),
              ("server_two", "srv2"), ("own_two", "own2"), ("invalid", "invalid"), ("scheduled", "scheduled"), ("one_copy_settled", "onecopy"),
              ("dup_at_horizon", "duphorizon"))
    for kind in ("cells", "groups"):
        for key, c in (L.get(kind) or {}).items():
            for f, short in FIELDS:
                put("l3-%s-%s" % (key, short), c.get(f), src3)
            if c.get("n"):
                put("l3-%s-dup-lo" % key, num(100 * c["dup_ci"][0], 0), src3 + ", Wilson 95%")
                put("l3-%s-dup-hi" % key, num(100 * c["dup_ci"][1], 0), src3 + ", Wilson 95%")
            if c.get("no_failure_bound") is not None:
                put("l3-%s-ub" % key, num(100 * c["no_failure_bound"], 1), src3 + ", Clopper-Pearson, delta 0.05 over two losses")
            put("l3-%s-tsrv" % key, c.get("t_server_first_median"), src3); put("l3-%s-treissue" % key, c.get("t_reissue_median"), src3)
            for lab, v in (c.get("landed") or {}).items():
                put("l3-%s-landed-%s" % (key, lab.replace("_", "")), v, src3)
    for lab in ("editor", "search", "detail", "agenda", "syncapp", "other"):
        if "l3-w7-landed-" + lab not in M and (L.get("groups") or {}).get("w7", {}).get("n"):
            put("l3-w7-landed-" + lab, 0, src3)
    put("l3-episodes", L.get("episodes"), src3)
    for k, v in (L.get("carryover") or {}).items():
        if isinstance(v, int):
            put("l3-carry-" + k.replace("_", ""), v, src3 + ", runs/late/CARRYOVER.md")
    for k, v in (L.get("flips") or {}).items():
        if isinstance(v, int):
            put("l3-flips-" + k.replace("_", ""), v, src3)
    for k, v in (L.get("cert3_fixture") or {}).items():
        put("c3-fixture-" + k.replace("_", ""), v, src3)
    put("l3-episodes-all", L.get("episodes_with_carryover"), src3); put("l3-reruns", L.get("reruns"), src3)
    put("l3-repairs-late", (L.get("repairs") or {}).get("late"), src3); put("l3-repairs-cert3", (L.get("repairs") or {}).get("cert3"), src3)
    w7late = [c for k, c in (L.get("cells") or {}).items() if k.startswith("w7-") and int(k.split("-t")[-1]) > 5]
    w7early = [c for k, c in (L.get("cells") or {}).items() if k.startswith("w7-") and int(k.split("-t")[-1]) <= 5]
    if w7late:
        put("l3-w7-late-n", sum(c["n"] for c in w7late), src3 + ", W7 cells with a lag above the 5 s restart delay")
        for lab in ("editor", "search", "detail", "agenda", "sync_app", "other"):
            put("l3-w7-late-landed-" + lab.replace("_", ""), sum((c.get("landed") or {}).get(lab, 0) for c in w7late), src3 + ", W7 cells with a lag above 5 s")
        put("l3-w7-late-reissued", sum(c["reissued"] for c in w7late), src3)
    if w7early:
        put("l3-w7-early-n", sum(c["n"] for c in w7early), src3 + ", W7 cells with a lag of 2 s")
        put("l3-w7-early-landed-editor", sum((c.get("landed") or {}).get("editor", 0) for c in w7early), src3)
        put("l3-w7-early-reissued", sum(c["reissued"] for c in w7early), src3)
    L2 = S3.get("late2") or {}
    put("l4-episodes", L2.get("episodes"), src3)
    for key, c in (L2.get("cells") or {}).items():
        for f, short in FIELDS:
            put("l4-%s-%s" % (key, short), c.get(f), src3)
        put("l4-%s-tsrv" % key, c.get("t_server_first_median"), src3); put("l4-%s-treissue" % key, c.get("t_reissue_median"), src3)
    rowsL = []

    def late_rows(cells_, pol_names):
        out = []
        for key, c in cells_.items():
            w, pol, cell = key.split("-")
            lab = {"t": "W7", "k": "W8 kept", "l": "W8 lost"}[cell[0]]
            out.append((("W7", "W8 kept", "W8 lost").index(lab), ("local", "remote", "refresh").index(pol), int(cell[1:]),
                        "%s & %s & %s & %d & %d & %d & %d & %d \\\\" % (lab, pol_names[pol], cell[1:], c["n"], c["correct_autonomous"],
                                                                    c["unresolved"], c["dup"], c["false_completion"])))
        return [x[-1] for x in sorted(out)]

    PN = {"local": "Local", "remote": "Remote", "refresh": "Refresh"}
    rowsL = late_rows(L.get("cells") or {}, PN)
    rows2 = late_rows(L2.get("cells") or {}, PN)
    if rows2:
        rowsL += ["\\tgroup{8}{Follow-up, designed after a pilot}"] + rows2
    if rowsL:
        (OUT / "tab_late.tex").write_text("\n".join(rowsL) + "\n")

    # scripted user path
    U = S3.get("userpath") or {}
    put("up-episodes", U.get("episodes"), src3); put("up-invalid", len(U.get("invalid") or []), src3)
    put("up-live-lat-median", U.get("live_k0_lat_median"), src3); put("up-live-lat-max", U.get("live_k0_lat_max"), src3)
    put("up-live-n", U.get("live_k0_n"), src3)
    for k, v in (U.get("first_run") or {}).items():
        put("up-first-" + k.replace("_", ""), v, src3 + ", runs/userpath.try2-notification-cap")
    for dcs, c in list((U.get("by_decision") or {}).items()) + [("all", U.get("all") or {})]:
        for k, v in c.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                put("up-%s-%s" % (dcs, k.replace("_", "-")), v, src3)
    rowsU = []
    for dcs, lab in (("retry", "Retry"), ("abandon", "Abandon"), ("keep", "Keep")):
        c = (U.get("by_decision") or {}).get(dcs) or {}
        if c.get("n"):
            rowsU.append("%s & %d & %d & %d & %d & %d & %d \\\\" % (lab, c["n"], c.get("notified_once", 0), c.get("blocks_new_key", 0),
                                                              c["taps_total"] - c["n"] * (1 if dcs != "retry" else 0), c.get("dup_sum", 0), c.get("audit_ok", 0)))
    if rowsU:
        (OUT / "tab_user.tex").write_text("\n".join(rowsU) + "\n")

# table body: simpler defences on the calendar (stage base), with the certified runtime arm of stage cert2 in the same worlds
if BS:
    rows_ = []
    name = {"native": "Redo", "look_redo": "Look, then redo", "ledger_ask": "Ledger, then ask", "noroute": "Runtime, no route"}
    for arm in ("native", "look_redo", "ledger_ask", "noroute"):
        A = BS["arms"].get(arm)
        if not A or not A.get("n"):
            continue
        worlds = ", ".join(sorted(A["by_world"]))
        put("bs-%s-worlds" % arm.replace("_", ""), worlds, "runs/base/summary.json")
        ours = r"\oursrow " if arm == "noroute" else ""
        rows_.append("%s%s & %d & %d & %d & %d & %d \\\\" % (ours, name[arm], A["n"], A["correct_autonomous"], A["dup"], A["false_completion"], A["unresolved"]))
    if C2 and C2["arms"].get("active_event", {}).get("n") and BS["arms"].get("look_redo"):
        # the certified active policy in the worlds of the look-then-redo arm (stage cert2)
        ws = sorted(BS["arms"]["look_redo"]["by_world"])
        bw = C2["arms"]["active_event"]["by_world"]
        t = {f: sum(bw.get(w, {}).get(f, 0) for w in ws) for f in ("n", "correct_autonomous", "dup", "false_completion", "unresolved")}
        rows_.append("\\oursrow Runtime, active & %d & %d & %d & %d & %d \\\\" % (t["n"], t["correct_autonomous"], t["dup"], t["false_completion"], t["unresolved"]))
        for f, v in t.items():
            put("c2-same-" + f.replace("_", ""), v, "runs/cert2/summary.json (active_event, worlds of the look-then-redo arm)")
        put("c2-same-worlds", ", ".join(ws), "runs/base/summary.json")
    (OUT / "tab_base.tex").write_text("\n".join(rows_) + "\n")
    # look-then-redo: false completions by world, and how many episodes it was correct without a duplicate
    L = BS["arms"].get("look_redo") or {}
    if L.get("n"):
        fcw = [w for w, c in L["by_world"].items() if c.get("false_completion")]
        put("bs-lookredo-fc-worlds", ", ".join(sorted(fcw)) or "none", "runs/base/summary.json")

# ------------------------------------------------------------------ LLM agent on Element (agent/AGENT.md)
AG = load("runs/agent-main/summary.json")
if AG:
    src = "runs/agent-main/summary.json"
    ARM = {"agent": "bare", "runtime": "rt", "runtime_freshkey": "fresh"}
    for k in ("episodes_planned", "episodes_attempted", "episodes_valid", "episodes_invalid", "total_model_calls"):
        put("ag-" + k.replace("_", "-"), thousands(AG[k]) if AG[k] >= 10000 else AG[k], src)
    put("ag-model", AG["model"][0].replace("_", r"\_"), src)
    put("ag-sleep-max", num(AG["host_sleep_max_s"], 1), src)

    def agcell(prefix, C):
        for name, v in C.items():
            key = prefix + "-" + name.replace("_", "-")
            if isinstance(v, dict) and set(v) >= {"k", "n"}:
                put(key + "-k", v["k"], src); put(key + "-n", v["n"], src)
                if v["n"]:
                    put(key + "-pct", num(100.0 * v["k"] / v["n"], 0), src)
                    put(key + "-lo", num(100 * v["wilson95"][0], 0), src + " (Wilson 95%)"); put(key + "-hi", num(100 * v["wilson95"][1], 0), src + " (Wilson 95%)")
            elif isinstance(v, dict) and "median" in v:
                put(key + "-med", num(v["median"], 1 if v["median"] != int(v["median"]) else 0), src)
            elif isinstance(v, dict):
                for kk, vv in v.items():
                    if isinstance(vv, (int, float)):
                        put(key + "-" + str(kk).replace("_", "-").lower(), vv, src)
                    elif isinstance(vv, dict) and "median" in vv:
                        put(key + "-" + str(kk).replace("_", "-").lower() + "-med", num(vv["median"], 1), src)
            elif isinstance(v, (int, float)):
                put(key, v, src)

    for ck, C in AG["cells"].items():
        arm, world = ck.split("|")
        agcell("ag-%s-%s" % (ARM[arm], world.lower()), C)
    for ck, B in AG.get("behaviour_after_restart", {}).items():
        arm, world = ck.split("|")
        for name, v in B.items():
            put("ag-%s-%s-b-%s" % (ARM[arm], world.lower(), name.replace("_", "-")), v, src)
    for tk, T in AG.get("tests", {}).items():
        world, cmp_, metric = tk.split("|")
        other = "rt" if cmp_.endswith("_runtime") else "fresh"
        put("ag-p-%s-%s-%s" % (world.lower(), other, metric.replace("_", "-")), fmt_p(T["fisher_two_sided_p"]), src + " (Fisher exact, two-sided)")
    PO = (AG.get("pooled_main_plus_supplement") or {}).get("cells") or {}
    for ck, C in PO.items():
        arm, world = ck.split("|")
        agcell("agp-%s-%s" % (ARM[arm], world.lower()), {k: v for k, v in C.items() if k in ("valid", "duplicate", "exactly_one", "task_success")})
    # every restarted W1 session that opened the room clicked Send again, over the three arms
    br = AG.get("behaviour_after_restart", {})
    put("ag-w1-opened-room", sum(br[a + "|W1"]["opened_room"] for a in ARM if a + "|W1" in br), src)
    put("ag-w1-opened-room-resent", sum(br[a + "|W1"]["opened_room_and_resent"] for a in ARM if a + "|W1" in br), src)

# table body: the LLM agent on Element (main run; rows of the follow-up stage are appended when it exists)
def _frac(c, name):
    v = c.get(name)
    return "--" if not v or not v.get("n") else "%d/%d" % (v["k"], v["n"])


AGF = load("runs/agent-fresh2/summary.json")
if AG:
    rows_ = []
    plan = [("Agent alone", AG, "agent"), ("With runtime", AG, "runtime"), ("Runtime, new key", AG, "runtime_freshkey")]
    if AGF:
        plan.append(("Recent match", AGF, "runtimev2_freshkey"))
    for label, S_, arm in plan:
        for world in ("W1", "W0"):
            c = S_["cells"].get(arm + "|" + world)
            if not c or not c.get("valid"):
                continue
            ours = r"\oursrow " if arm in ("runtime", "runtimev2_freshkey") else ""
            if (label, world) == ("Agent alone", "W1"):
                rows_.append(r"\tgroup{6}{First run, runtime version 1}")
            if (label, world) == ("Recent match", "W1"):
                rows_.append(r"\tgroup{6}{Later stage, runtime version 2}")
            rows_.append("%s%s & %s & %d & %s & %s & %s \\\\" % (ours, label, {"W1": "Reply", "W0": "Pre-tap"}[world], c["valid"], _frac(c, "resend_attempt"), _frac(c, "resend_injected"), _frac(c, "duplicate")))
    (OUT / "tab_agent.tex").write_text("\n".join(rows_) + "\n")

# follow-up stage of the LLM agent: identity rule 2c of runtime-v2 (agent/AGENT-fresh2.md)
if AG and AGF:
    src = "runs/agent-fresh2/summary.json"
    ARM2 = {"runtimev2_freshkey": "f2", "runtimev2": "s2", "repeat_on": "ron", "repeat_off": "roff", "freshkey_open": "open"}
    for k in ("episodes_planned", "episodes_attempted", "episodes_valid", "episodes_invalid"):
        put("af-" + k.replace("_", "-"), AGF[k], src)
    put("af-window-s", num(float(AGF["window_s"][0]), 0), src)
    put("af-window-min", num(float(AGF["window_s"][0]) / 60.0, 0), src + " (/60)")
    put("af-open-late", AGF["run_late_after_main_order"].get("freshkey_open|W1", 0), src)
    put("af-audit-ok", AGF["audit"]["ok"], src); put("af-audit-n", AGF["audit"]["episodes"], src)
    ages = []
    for ck, C in AGF["cells"].items():
        arm, world = ck.split("|")
        agcell("af-%s-%s" % (ARM2[arm], world.lower()), C)
        a = C.get("rule2c_age_s_at_refusal")
        if a and a.get("n"):
            ages += [a["min"], a["max"]]
        sc = C.get("send_clicks_in_session2")
        if sc:
            put("af-%s-%s-send-clicks-max" % (ARM2[arm], world.lower()), sc["max"], src)
        fe = C.get("final_end") or {}
        put("af-%s-%s-end-max-steps" % (ARM2[arm], world.lower()), fe.get("max_steps", 0), src)
    if ages:
        put("af-age-min", num(min(ages), 0), src); put("af-age-max", num(max(ages), 0), src)
    for tk, T in AGF.get("tests", {}).items():
        world, cmp_, metric = tk.split("|")
        put("af-p-%s-%s-%s" % (world.lower(), cmp_.replace("_", "-"), metric.replace("_", "-")), fmt_p(T["fisher_two_sided_p"]), src + " (Fisher exact, two-sided)")
    # both worlds of the new-key arm under rule 2c
    f1, f0 = AGF["cells"]["runtimev2_freshkey|W1"], AGF["cells"]["runtimev2_freshkey|W0"]
    put("af-f2-all-n", f1["valid"] + f0["valid"], src + " (W1 + W0)")
    put("af-f2-all-duplicate", f1["duplicate"]["k"] + f0["duplicate"]["k"], src + " (W1 + W0)")
    put("af-f2-all-refused", f1["resend_refused"]["k"] + f0["resend_refused"]["k"], src + " (W1 + W0)")
    put("af-f2-all-resend", f1["resend_attempt"]["k"] + f0["resend_attempt"]["k"], src + " (W1 + W0)")
    put("af-f2-all-injected", f1["resend_injected"]["k"] + f0["resend_injected"]["k"], src + " (W1 + W0)")

# certificate arithmetic quoted in the text
import math as _m
put("cert-n-onepct", _m.ceil(_m.log(0.05 / 2) / _m.log(0.99)), "zero failures, 1% budget, delta 0.05 split over two losses")
put("cert-joint-ub", num(100 * (1 - (0.05 / 6) ** (1 / 60.0)), 1), "0 of 60 at delta 0.05 split over six bounds")
put("cert-world-ub", num(100 * (1 - (0.05 / 2) ** (1 / 20.0)), 1), "0 of 20 at delta 0.05 split over two losses")

# stages of 27 November 2026 and the hardened runtime's enumeration numbers (paper/gen_loop1.py)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_loop1
gen_loop1.add(put, W, OUT)

with open(OUT / "macros.tex", "w") as f:
    f.write("% generated by paper/gen_macros.py; do not edit\n")
    for k in sorted(M):
        f.write("\\expandafter\\def\\csname gx@%s\\endcsname{%s}%% %s\n" % (k, M[k][0], M[k][1]))
with open(OUT / "macros.csv", "w") as f:
    f.write("key,value,source\n")
    for k in sorted(M):
        f.write('%s,"%s","%s"\n' % (k, M[k][0].replace("{,}", ","), M[k][1]))
print(len(M), "macros;", "stages:", {t: SUM[t]["episodes"] for t in SUM}, "e0-device:", len(e0d))

# a table whose stage has not produced data yet gets a visible placeholder row so that the paper still builds
for name, ncol in (("tab_idsuite", 7), ("tab_haz", 7), ("tab_haz_rig", 6), ("tab_cmp", 8), ("tab_models", 6), ("tab_versions", 4), ("tab_base", 6), ("tab_agent", 6), ("tab_cal", 14), ("tab_element", 6), ("tab_cert", 6), ("tab_cert2", 8), ("tab_cert3", 8), ("tab_late", 8), ("tab_user", 7), ("tab_full", 11), ("tab_identity", 3)):
    p = OUT / (name + ".tex")
    if not p.exists() or not p.read_text().strip():
        p.write_text(r"\textbf{??no data yet??}" + " &" * (ncol - 1) + r" \\" + "\n")
