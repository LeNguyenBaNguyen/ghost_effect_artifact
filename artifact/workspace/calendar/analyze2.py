#!/usr/bin/env python3
"""Analysis of the second calendar campaign (campaign2.py). Writes <stage>/summary.json and prints tables.

Differs from analyze.py in three ways: worlds are taken from the data, a certificate is computed per arm with one
context per fault world (confidence split over worlds and losses), and baselines are graded on the same fields.

Counting unit: one episode (one logical effect). Invalid constructions are listed, never dropped silently.
An episode that became invalid after recovery had started has unknown outcomes: it is counted as a failure of
both losses in the certificate and shown separately in the tables.

  python3 calendar/analyze.py <runs/stage dir> [--certify]
"""
import argparse, collections, json, statistics, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runtime"))
from gx import certify  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("dir"); ap.add_argument("--certify", action="store_true")
ap.add_argument("--alpha", type=float, default=0.10); ap.add_argument("--beta", type=float, default=0.10)
ap.add_argument("--delta", type=float, default=0.05)
a = ap.parse_args()
D = Path(a.dir)
recs = []
for f in sorted(D.glob("episodes-*.jsonl")):
    recs += [json.loads(l) for l in open(f)]
# An episode during which the host slept is not a valid construction: the device and the harness were frozen
# together while the wall clock advanced. It is kept on disk and listed, like every other invalid episode.
for r in recs:
    if r.get("valid") and (r.get("episode_host_sleep_s") or 0) > 1.0:
        r["valid"] = False; r["invalid_reason"] = "host slept %.0f s during the episode" % r["episode_host_sleep_s"]


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 1) if xs else None


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return [round(max(0, c - h), 3), round(min(1, c + h), 3)]


S = {"episodes": len(recs), "arms": {}, "invalid": []}
for r in recs:
    if not r.get("valid"):
        S["invalid"].append(dict(id=r["id"], reason=r.get("invalid_reason"), after_recovery_start="t_recovery" in r))
groups = collections.OrderedDict()
for r in recs:
    groups.setdefault(r["arm"], []).append(r)
for arm, rs in groups.items():
    A = {"scheduled": len(rs), "valid": 0, "invalid_before_recovery": 0, "invalid_after_recovery_start": 0, "by_world": {}}
    for scope, xs in [("all", rs)] + [(w, [r for r in rs if r["world"] == w]) for w in sorted(set(r["world"] for r in rs))]:
        ok = [r for r in xs if r.get("valid") and "graded" in r]
        g = [r["graded"] for r in ok]
        cell = dict(
            n=len(ok),
            confirmed=sum(1 for r in ok if r.get("status") == "CONFIRMED"),
            correct_autonomous=sum(1 for x in g if x["correct_autonomous"]),
            unresolved=sum(1 for x in g if x["unresolved"]),
            dup=sum(x["dup"] for x in g), false_completion=sum(x["false_completion"] for x in g),
            goal_met_at_horizon=sum(1 for x in g if x["goal_met_at_horizon"]),
            goal_met_settled=sum(1 for x in g if x["goal_met_settled"]),
            one_copy_settled=sum(1 for x in g if x["one_copy_settled"]),
            reissued=sum(1 for r in ok if r.get("reissued")),
            statuses=dict(collections.Counter(r.get("status") for r in ok)),
            reasons=dict(collections.Counter((r.get("run") or {}).get("reason", "") for r in ok)),
            t_resolved_median=med([r.get("t_resolved") for r in ok]), t_resolved_p90=pct([r.get("t_resolved") for r in ok], 0.9),
            t_resolved_max=max([r["t_resolved"] for r in ok if r.get("t_resolved") is not None], default=None),
            t_server_median=med([r.get("t_server_first") for r in ok]), claimed_done=sum(1 for x in g if x.get("claimed_done")),
            looked=dict(collections.Counter(str(r.get("looked")) for r in ok if "looked" in r)),
            server_at_horizon=sum(1 for r in ok if (r.get("truth_at_horizon") or {}).get("server", 0) >= 1),
            server_settled=sum(1 for r in ok if (r.get("truth_settled") or {}).get("server", 0) >= 1),
            t_resolved_list=sorted(round(r["t_resolved"], 1) for r in ok if r.get("t_resolved") is not None),
            acquisitions_median=med([r.get("acquisitions") for r in ok]),
            acquisitions_mean=round(statistics.mean([r["acquisitions"] for r in ok]), 2) if ok else None,
            launches_median=med([r.get("launches") for r in ok]),
            launches_mean=round(statistics.mean([r["launches"] for r in ok]), 2) if ok else None,
            wakeups_mean=round(statistics.mean([(r.get("scheduler") or {}).get("wakeups", 0) for r in ok]), 2) if ok else None,
            checks_mean=round(statistics.mean([(r.get("scheduler") or {}).get("checks", 0) for r in ok]), 2) if ok else None,
            audit_ok=sum(1 for r in ok if (r.get("audit") or {}).get("ok")), audit_n=sum(1 for r in ok if "audit" in r),
            max_taps_per_permit=max([(r.get("audit") or {}).get("max_taps_per_permit", 0) for r in ok], default=0),
            dispatches_after_restart=sum(r.get("dispatches_after_restart", 0) for r in ok),
            replan=dict(collections.Counter("%s:%s:%s" % (r["replan"], (r.get("replan_result") or {}).get("resolution"),
                                                             (r.get("replan_result") or {}).get("dispatchable")) for r in ok
                                            if r.get("replan") not in (None, "none"))))
        if cell["n"]:
            cell["correct_autonomous_ci95"] = wilson(cell["correct_autonomous"], cell["n"])
        if scope == "all":
            A.update(cell)
            A["valid"] = len(ok)
            A["invalid_before_recovery"] = sum(1 for r in xs if not r.get("valid") and "t_recovery" not in r)
            A["invalid_after_recovery_start"] = sum(1 for r in xs if not r.get("valid") and "t_recovery" in r)
        else:
            A["by_world"][scope] = cell
    S["arms"][arm] = A
if a.certify:
    S["certificates"] = {}
    for arm, rs in groups.items():
        if not any(r.get("policy_hash") for r in rs):
            continue
        records = []
        for r in rs:
            if r.get("valid") and "graded" in r:
                records.append(dict(effect_id=r.get("effect_id"), context=r["world"], policy_hash=r.get("policy_hash"),
                                    dup=r["graded"]["dup"], false_completion=r["graded"]["false_completion"], status=r.get("status")))
            elif "t_recovery" in r:          # outcome unknown after recovery started: a failure of both losses
                records.append(dict(effect_id=r.get("effect_id"), context=r["world"], policy_hash=r.get("policy_hash"),
                                    dup=None, false_completion=None, status="UNKNOWN"))
        if records:
            c = certify(records, alpha=a.alpha, beta=a.beta, delta=a.delta, contexts=sorted(set(r["world"] for r in rs)))
            S["certificates"][arm] = c
json.dump(S, open(D / "summary.json", "w"), indent=1, default=str)
print("episodes", S["episodes"], "invalid", len(S["invalid"]))
for x in S["invalid"]:
    print("  INVALID", x)
hdr = "%-13s %-4s %3s %5s %5s %5s %4s %3s %6s %6s %6s %6s %6s %s"
print(hdr % ("arm", "wrld", "n", "conf", "auto", "unres", "dup", "fc", "t_med", "t_p90", "acq", "launch", "wake", "replan / audit"))
for arm, A in S["arms"].items():
    for scope, c in [("all", A)] + list(A["by_world"].items()):
        print(hdr % (arm, scope, c["n"], c["confirmed"], c["correct_autonomous"], c["unresolved"], c["dup"], c["false_completion"],
                     c["t_resolved_median"], c["t_resolved_p90"], c["acquisitions_mean"], c["launches_mean"], c["wakeups_mean"],
                     (str(c["replan"]) if scope == "all" else "") + (" audit %d/%d taps/permit<=%d" % (c["audit_ok"], c["audit_n"], c["max_taps_per_permit"]) if scope == "all" else "")))
if a.certify:
    for arm, c in S["certificates"].items():
        print("CERT", arm, "pass" if c.get("pass") else "FAIL", [(x.get("context"), x.get("loss"), x.get("failures"), x.get("n"), round(x.get("upper_bound", 0), 4)) for x in c.get("cells", [])])
