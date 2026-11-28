#!/usr/bin/env python3
"""Analysis of the Element campaign (element/campaign.py). Writes <stage>/summary.json and prints a table.
Counting unit: one episode (one logical effect). Invalid constructions are listed, never dropped silently; an
episode that became invalid after recovery had started counts as a failure of both losses in the certificate.

  python3 element/analyze.py <runs/stage dir> [--certify]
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
for r in recs:
    if r.get("valid") and (r.get("episode_host_sleep_s") or 0) > 1.0:
        r["valid"] = False; r["invalid_reason"] = "host slept %.0f s during the episode" % r["episode_host_sleep_s"]


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs), 1) if xs else None


def pct(xs, q):
    xs = sorted(x for x in xs if x is not None)
    return round(xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))], 1) if xs else None


def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.mean(xs), 2) if xs else None


S = {"episodes": len(recs), "arms": {}, "invalid": []}
for r in recs:
    if not r.get("valid"):
        S["invalid"].append(dict(id=r["id"], reason=r.get("invalid_reason"), after_recovery_start="t_resolved" in r or "status" in r))
groups = collections.OrderedDict()
for r in sorted(recs, key=lambda r: r["arm"]):
    groups.setdefault(r["arm"], []).append(r)
for arm, rs in groups.items():
    A = {"scheduled": len(rs), "by_world": {}}
    for scope, xs in [("all", rs)] + [(w, [r for r in rs if r["world"] == w]) for w in ("W0", "W1", "W1d")]:
        ok = [r for r in xs if r.get("valid") and "graded" in r]
        g = [r["graded"] for r in ok]
        cell = dict(
            n=len(ok), confirmed=sum(1 for r in ok if r.get("status") == "CONFIRMED"),
            correct_autonomous=sum(1 for x in g if x.get("correct_autonomous")),
            unresolved=sum(1 for x in g if x.get("unresolved")),
            dup=sum(x["dup"] for x in g), false_completion=sum(x["false_completion"] for x in g),
            goal_met_at_horizon=sum(1 for x in g if x.get("goal_met_at_horizon")),
            reissued=sum(1 for r in ok if r.get("reissued")),
            statuses=dict(collections.Counter(str(r.get("status")) for r in ok)),
            reasons=dict(collections.Counter(str(r.get("reason")) for r in ok)),
            authorities=dict(collections.Counter(",".join(r.get("authorities") or []) for r in ok)),
            server_copies=dict(collections.Counter(str(r.get("server_settled")) for r in ok)),
            t_resolved_median=med([r.get("t_resolved") for r in ok]), t_resolved_p90=pct([r.get("t_resolved") for r in ok], 0.9),
            t_resolved_max=max([r["t_resolved"] for r in ok if r.get("t_resolved") is not None], default=None),
            acquisitions_mean=mean([r.get("acquisitions") for r in ok]), acquisitions_median=med([r.get("acquisitions") for r in ok]),
            audit_ok=sum(1 for r in ok if (r.get("audit") or {}).get("ok")), audit_n=sum(1 for r in ok if "audit" in r),
            max_taps_per_permit=max([(r.get("audit") or {}).get("max_taps_per_permit", 0) for r in ok], default=0),
            dispatches_after_restart=sum(r.get("dispatches_after_restart", 0) for r in ok),
            replan=dict(collections.Counter("%s:%s:%s" % (r["replan"], (r.get("replan_result") or {}).get("resolution"),
                                                             (r.get("replan_result") or {}).get("dispatchable")) for r in ok
                                            if r.get("replan") not in (None, "none"))))
        if scope == "all":
            A.update(cell); A["valid"] = len(ok); A["invalid"] = len(xs) - len(ok)
        else:
            A["by_world"][scope] = cell
    S["arms"][arm] = A
if a.certify:
    S["certificates"] = {}
    for arm, rs in groups.items():
        if arm == "native":
            continue
        records = []
        for r in rs:
            if r.get("valid") and "graded" in r:
                records.append(dict(effect_id=r.get("effect_id"), context=arm, policy_hash=r.get("policy_hash"),
                                    dup=r["graded"]["dup"], false_completion=r["graded"]["false_completion"], status=r.get("status")))
            elif r.get("effect_id") and ("status" in r or "t_resolved" in r):
                records.append(dict(effect_id=r.get("effect_id"), context=arm, policy_hash=r.get("policy_hash"),
                                    dup=None, false_completion=None, status="UNKNOWN"))
        if records:
            S["certificates"][arm] = certify(records, alpha=a.alpha, beta=a.beta, delta=a.delta, contexts=[arm])
json.dump(S, open(D / "summary.json", "w"), indent=1, default=str)
print("episodes", S["episodes"], "invalid", len(S["invalid"]))
for x in S["invalid"]:
    print("  INVALID", x)
hdr = "%-8s %-4s %3s %5s %5s %5s %4s %3s %5s %6s %6s %6s  %s"
print(hdr % ("arm", "wrld", "n", "conf", "auto", "unres", "dup", "fc", "reis", "t_med", "t_p90", "acq", "authorities / copies / replan"))
for arm, A in S["arms"].items():
    for scope, c in [("all", A)] + list(A["by_world"].items()):
        print(hdr % (arm, scope, c["n"], c["confirmed"], c["correct_autonomous"], c["unresolved"], c["dup"], c["false_completion"],
                     c["reissued"], c["t_resolved_median"], c["t_resolved_p90"], c["acquisitions_mean"],
                     "%s %s %s" % (c["authorities"], c["server_copies"], c["replan"] if scope == "all" else "")))
if a.certify:
    for arm, c in S["certificates"].items():
        print("CERT", arm, "pass" if c.get("pass") else "FAIL", [(x.get("loss"), x.get("failures"), x.get("n"), round(x.get("upper_bound", 0), 4)) for x in c.get("cells", [])])
