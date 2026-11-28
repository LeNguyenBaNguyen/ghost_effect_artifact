#!/usr/bin/env python3
"""Analysis of the third campaign: pooled per-world certification (cert2 + cert3, element-cert2 + element-cert3),
the late-commit worlds (stage late) and the scripted user path (stage userpath). Plan: runs/CERT3-PLAN.md.

Writes runs/summary3.json. Counting rules are those of analyze2.py and element-cert2/cert2_analyze.py:
a valid episode counts by its graded losses, an episode that became invalid after recovery had started counts as a
failure of both losses, an episode invalid before that is listed and not counted, and an episode with more than 1 s
of host sleep is invalid.

  python3 calendar/analyze3.py
"""
import collections, json, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime"))
from gx.certify import clopper_pearson_upper  # noqa: E402

R = W / "runs"
DELTA, TARGET = 0.05, 0.05


def load(stage):
    recs = []
    for f in sorted((R / stage).glob("episodes-*.jsonl")):
        recs += [json.loads(l) for l in open(f)]
    for r in recs:
        if r.get("valid") and (r.get("episode_host_sleep_s") or 0) > 1.0:
            r["valid"] = False; r["invalid_reason"] = "host slept %.0f s during the episode" % r["episode_host_sleep_s"]
    return recs


def counted(r, element=False):
    """None: not counted. Else (dup, fc) with None meaning unknown (a failure)."""
    if r.get("valid") and "graded" in r:
        return r["graded"]["dup"], r["graded"]["false_completion"]
    started = (r.get("effect_id") and ("status" in r or "t_resolved" in r)) if element else ("t_recovery" in r)
    return (None, None) if started else None


def cell_counts(rs, element=False):
    ok = [r for r in rs if r.get("valid") and "graded" in r]
    c = [counted(r, element) for r in rs]
    c = [x for x in c if x is not None]
    return dict(scheduled=len(rs), valid=len(ok), invalid=len(rs) - len(ok), n=len(c),
                dup=sum(1 for x in c if x[0] != 0), false_completion=sum(1 for x in c if x[1] != 0),
                confirmed=sum(1 for r in ok if r.get("status") == "CONFIRMED"),
                correct_autonomous=sum(1 for r in ok if r["graded"].get("correct_autonomous")),
                unresolved=sum(1 for r in ok if r["graded"].get("unresolved")),
                reissued=sum(1 for r in ok if r.get("reissued")),
                audit_ok=sum(1 for r in ok if (r.get("audit") or {}).get("ok")))


def ub(f, n, tests):
    return clopper_pearson_upper(f, n, 1 - DELTA / tests) if n else None


S = {"delta": DELTA, "target": TARGET, "policies": {}, "late": {}, "userpath": {}}

# ---------------------------------------------------------------------------------------------- pooled certification
FAMILIES = [("remote", "active_event", "cert2", "cert3", ("W0", "W1", "W2", "W3", "W4", "W5", "W6"), False),
            ("local", "local", "cert2", "cert3", ("W0", "W1", "W2", "W5"), False),
            ("element", "runtime", "element-cert2", "element-cert3", ("W0", "W1", "W1d"), True)]
for name, arm, st1, st2, worlds, element in FAMILIES:
    r1 = [r for r in load(st1) if r.get("arm") == arm]
    r2 = [r for r in load(st2) if r.get("arm") == arm]
    tests = 2 * len(worlds)
    P = dict(arm=arm, worlds=list(worlds), tests=tests, stage1=st1, stage2=st2, by_world={},
             policy_hashes=sorted({str(r.get("policy_hash")) for r in r1 + r2 if r.get("policy_hash")}),
             invalid=[dict(id=r["id"], reason=r.get("invalid_reason")) for r in r1 + r2 if not (r.get("valid") and "graded" in r)])
    for w in worlds:
        a, b = [r for r in r1 if r["world"] == w], [r for r in r2 if r["world"] == w]
        c1, c2, cp = cell_counts(a, element), cell_counts(b, element), cell_counts(a + b, element)
        for c in (c1, c2, cp):
            c["bound_dup"], c["bound_fc"] = ub(c["dup"], c["n"], tests), ub(c["false_completion"], c["n"], tests)
            c["bound"] = max(c["bound_dup"], c["bound_fc"]) if c["n"] else None
        P["by_world"][w] = dict(stage1=c1, stage2=c2, pooled=cp)
    for key in ("stage1", "stage2", "pooled"):
        cs = [P["by_world"][w][key] for w in worlds]
        ns = [c["n"] for c in cs]
        P[key] = dict(n_min=min(ns), n_max=max(ns), n_total=sum(ns), scheduled=sum(c["scheduled"] for c in cs),
                      invalid=sum(c["invalid"] for c in cs),
                      failures=sum(c["dup"] + c["false_completion"] for c in cs),
                      dup=sum(c["dup"] for c in cs), false_completion=sum(c["false_completion"] for c in cs),
                      bound_max=max([c["bound"] for c in cs if c["bound"] is not None], default=None),
                      correct_autonomous=sum(c["correct_autonomous"] for c in cs), unresolved=sum(c["unresolved"] for c in cs),
                      reissued=sum(c["reissued"] for c in cs), audit_ok=sum(c["audit_ok"] for c in cs), valid=sum(c["valid"] for c in cs))
        P[key]["pass_target"] = P[key]["bound_max"] is not None and P[key]["bound_max"] <= TARGET and P[key]["n_min"] > 0
    P["complete"] = all(P["by_world"][w]["stage2"]["scheduled"] > 0 for w in worlds)
    S["policies"][name] = P

# ---------------------------------------------------------------------------------------------- late-commit worlds
late_all = load("late")
late2 = load("late2")
OWN_CAL = "alice/alice/cal"


def ids(name):
    f = R / "late" / name
    return {l.strip() for l in f.read_text().splitlines() if l.strip() and not l.startswith("#")} if f.exists() else set()


# Episodes that started on a rig whose default calendar an earlier late tap had changed (runs/late/CARRYOVER.md):
# reported as their own group, not counted in the cells; their cells are filled by the `-rerun` episodes.
CARRY = ids("CARRYOVER.txt")
carry = [r for r in late_all if r["id"] in CARRY]
late = [r for r in late_all if r["id"] not in CARRY]


def flipped(r):
    """Did this episode leave the calendar app's default calendar changed? (fixture record, or the one case found before the record existed)"""
    return r["id"] in ids("FLIPPED.txt") or ((r.get("fixture") or {}).get("default_calendar_after") not in (None, "", OWN_CAL))


def wil(k, n, z=1.96):
    if not n:
        return [None, None]
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [max(0.0, c - h), min(1.0, c + h)]


def landed(r):
    f = ((r.get("late_tap") or {}).get("focus_before") or "")
    for key, lab in (("EditEventActivity", "editor"), ("SearchActivity", "search"), ("EventInfoActivity", "detail"),
                     ("AllInOneActivity", "agenda"), ("davdroid", "sync_app")):
        if key in f:
            return lab
    return "other"


def late_cell(rs):
    ok = [r for r in rs if r.get("valid") and "graded" in r]
    c = cell_counts(rs)
    c.update(dup_ci=wil(c["dup"], c["n"]), fc_ci=wil(c["false_completion"], c["n"]),
             no_failure_bound=clopper_pearson_upper(0, c["n"], 1 - DELTA / 2) if c["n"] and not (c["dup"] or c["false_completion"]) else None,
             landed=dict(collections.Counter(landed(r) for r in ok if r["world"] == "W7")),
             restarts_on_adapter_error=sum(1 for r in ok if r.get("controller_restarts_on_adapter_error")),
             one_copy_settled=sum(1 for r in ok if r["graded"].get("one_copy_settled")),
             server_two=sum(1 for r in ok if (r.get("truth_settled") or {}).get("server", 0) > 1),
             own_two=sum(1 for r in ok if (r.get("truth_settled") or {}).get("own", 0) > 1),
             dup_at_horizon=sum(1 for r in ok if max(r["truth_at_horizon"]["own"], r["truth_at_horizon"]["server"]) > 1),
             t_server_first_median=(round(statistics.median([r["t_server_first"] for r in ok if r.get("t_server_first") is not None]), 1)
                                    if any(r.get("t_server_first") is not None for r in ok) else None),
             t_reissue_median=(round(statistics.median([x for x in (next((y["t"] - r["t_recovery"] for y in r.get("adapter_log", [])
                                                                  if y["call"] == "dispatch"), None) for r in ok) if x is not None]), 1)
                               if any(any(y["call"] == "dispatch" for y in r.get("adapter_log", [])) for r in ok) else None),
             invalid_list=[dict(id=r["id"], reason=r.get("invalid_reason")) for r in rs if not (r.get("valid") and "graded" in r)])
    return c


cells = collections.OrderedDict()
for r in late:
    key = "%s-%s-%s%d" % (r["world"].lower(), "local" if r["arm"] == "local" else "remote", (r.get("trace") or "t")[:1], r["lag"])
    cells.setdefault(key, []).append(r)
cells2 = collections.OrderedDict()
for r in late2:
    key = "%s-%s-%s%d" % (r["world"].lower(), {"active_event": "remote", "refresh": "refresh"}[r["arm"]], (r.get("trace") or "t")[:1], r["lag"])
    cells2.setdefault(key, []).append(r)
S["late"]["cells"] = {k: late_cell(v) for k, v in sorted(cells.items())}
groups = {"w7": [r for r in late if r["world"] == "W7"], "w7-local": [r for r in late if r["world"] == "W7" and r["arm"] == "local"],
          "w7-remote": [r for r in late if r["world"] == "W7" and r["arm"] != "local"],
          "w8-kept": [r for r in late if r["world"] == "W8" and r.get("trace") == "kept"],
          "w8-lost": [r for r in late if r["world"] == "W8" and r.get("trace") == "lost"], "all": late}
S["late"]["groups"] = {k: late_cell(v) for k, v in groups.items()}
S["late"]["episodes"] = len(late)
S["late"]["episodes_with_carryover"] = len(late_all)
S["late"]["reruns"] = sum(1 for r in late if r.get("replaces"))
okc = [r for r in carry if r.get("valid") and "graded" in r]
S["late"]["carryover"] = dict(episodes=len(carry), valid=len(okc), invalid=len(carry) - len(okc),
                              false_completion=sum(r["graded"]["false_completion"] for r in okc), dup=sum(r["graded"]["dup"] for r in okc),
                              local=sum(1 for r in okc if r["arm"] == "local"), remote=sum(1 for r in okc if r["arm"] != "local"),
                              audit_ok=sum(1 for r in okc if (r.get("audit") or {}).get("ok")),
                              one_copy_settled=sum(1 for r in okc if r["graded"].get("one_copy_settled")),
                              ids=sorted(r["id"] for r in carry))
valid_late = [r for r in late + late2 if r.get("valid")]
S["late"]["flips"] = dict(episodes=sum(1 for r in valid_late if flipped(r)), ids=sorted(r["id"] for r in valid_late if flipped(r)),
                          w7=sum(1 for r in valid_late if flipped(r) and r["world"] == "W7"),
                          with_fixture_record=sum(1 for r in valid_late if r.get("fixture")),
                          detail_landings=sum(1 for r in valid_late if r["world"] == "W7" and landed(r) == "detail"))
S["late"]["repairs"] = dict(late=sum(1 for r in late_all + late2 if (r.get("fixture") or {}).get("repaired_to")),
                            cert3=sum(1 for r in load("cert3") if (r.get("fixture") or {}).get("repaired_to")))
cert3_fix = [r for r in load("cert3") if r.get("fixture")]
S["late"]["cert3_fixture"] = dict(with_record=len(cert3_fix), repaired=sum(1 for r in cert3_fix if r["fixture"].get("repaired_to")),
                                  changed_after=sum(1 for r in cert3_fix if r["fixture"].get("default_calendar_after") not in (None, "", OWN_CAL)))
S["late2"] = {"episodes": len(late2), "cells": {k: late_cell(v) for k, v in sorted(cells2.items())}}

# ---------------------------------------------------------------------------------------------- user path
up = load("userpath")
up_first = load("userpath.try2-notification-cap")
okf = [r for r in up_first if r.get("valid") and r.get("checks")]
U = {"episodes": len(up), "by_decision": {}, "invalid": [dict(id=r["id"], reason=r.get("invalid_reason")) for r in up if not r.get("valid")]}
okup = [r for r in up if r.get("valid") and r.get("checks")]
names = sorted({k for r in okup for k in r["checks"]})


def upcell(rs):
    c = dict(n=len(rs))
    for k in names:
        vals = [r["checks"][k] for r in rs if k in r["checks"]]
        if vals and all(isinstance(v, bool) for v in vals):
            c[k] = sum(vals); c[k + "_n"] = len(vals)
        elif vals:
            c[k + "_max"] = max(vals); c[k + "_min"] = min(vals); c[k + "_sum"] = sum(vals)
    lat = [r["notice_latency_s"] for r in rs if r.get("notice_latency_s") is not None]
    for kk in ("k0", "k1", "k2"):
        l2 = [r["notice_latency_s"] for r in rs if r.get("notice_latency_s") is not None and r["kill"] == kk]
        c["lat_%s_n" % kk] = len(l2)
        c["lat_%s_median" % kk] = round(statistics.median(l2), 1) if l2 else None
        c["lat_%s_max" % kk] = round(max(l2), 1) if l2 else None
    c["lat_median"] = round(statistics.median(lat), 1) if lat else None
    c["lat_max"] = round(max(lat), 1) if lat else None
    c["lat_min"] = round(min(lat), 1) if lat else None
    c["kills"] = sum(len(r.get("crashes") or []) for r in rs)
    c["episodes_with_kill"] = sum(1 for r in rs if r.get("crashes"))
    c["taps_total"] = sum(len(r.get("taps") or []) for r in rs)
    c["final_status"] = dict(collections.Counter(r.get("status_final") for r in rs))
    c["server_one"] = sum(1 for r in rs if (r.get("truth_settled") or {}).get("server") == 1)
    return c


for dcs in ("retry", "abandon", "keep"):
    U["by_decision"][dcs] = upcell([r for r in okup if r["decision"] == dcs])
U["all"] = upcell(okup)
U["all"]["up_down_at_deadline"] = sum(1 for r in okup if r.get("down_at_deadline"))
live = [r for r in okup if not r.get("down_at_deadline") and r["kill"] == "k0" and r.get("notice_latency_s") is not None]
U["live_k0_lat_median"] = round(statistics.median([r["notice_latency_s"] for r in live]), 1) if live else None
U["live_k0_lat_max"] = round(max([r["notice_latency_s"] for r in live]), 1) if live else None
U["live_k0_n"] = len(live)
U["first_run"] = dict(episodes=len(up_first), valid=len(okf),
                      not_shown=sum(1 for r in okf if r["checks"].get("notice_shown") == 0 and r["checks"].get("notice_posts", 0) >= 1),
                      shown_once=sum(1 for r in okf if r["checks"].get("notified_once")),
                      other_checks_failed=sum(1 for r in okf for k, v in r["checks"].items() if v is False and k != "notified_once"),
                      dup=sum(r["checks"].get("dup", 0) for r in okf))
S["userpath"] = U

json.dump(S, open(R / "summary3.json", "w"), indent=1, default=str)
for name, P in S["policies"].items():
    for key in ("stage1", "stage2", "pooled"):
        x = P[key]
        print("%-8s %-7s n %3d..%3d total %4d invalid %d failures %d bound max %s pass5 %s" % (
            name, key, x["n_min"], x["n_max"], x["n_total"], x["invalid"], x["failures"],
            None if x["bound_max"] is None else round(100 * x["bound_max"], 2), x["pass_target"]))
print("late:", S["late"]["episodes"], "carryover", S["late"]["carryover"], "flips", S["late"]["flips"], "cert3 fixture", S["late"]["cert3_fixture"])
for k, c in S["late"]["cells"].items():
    print("  %-18s n %2d conf %2d auto %2d open %2d dup %2d fc %d reissued %2d audit %2d restarts %d landed %s srv2 %d t_srv %s inv %d" % (
        k, c["n"], c["confirmed"], c["correct_autonomous"], c["unresolved"], c["dup"], c["false_completion"], c["reissued"], c["audit_ok"],
        c["restarts_on_adapter_error"], c["landed"], c["server_two"], c["t_server_first_median"], c["invalid"]))
for k, c in S["late2"]["cells"].items():
    print("  late2 %-18s n %2d conf %2d auto %2d open %2d dup %2d fc %d reissued %2d audit %2d srv2 %d t_srv %s t_reissue %s inv %d" % (
        k, c["n"], c["confirmed"], c["correct_autonomous"], c["unresolved"], c["dup"], c["false_completion"], c["reissued"], c["audit_ok"],
        c["server_two"], c["t_server_first_median"], c["t_reissue_median"], c["invalid"]))
print("userpath:", U["episodes"], "invalid", len(U["invalid"]))
for dcs, c in U["by_decision"].items():
    print(" ", dcs, {k: v for k, v in c.items() if not k.endswith("_n") or k == "n"})
