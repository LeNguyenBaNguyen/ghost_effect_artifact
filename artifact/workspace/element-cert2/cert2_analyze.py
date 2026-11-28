#!/usr/bin/env python3
"""Analysis of runs/element-cert2: the existing Element analysis (element/analyze.py --certify, unchanged, which writes
summary.json with the pooled certificate), plus per-world bounds added under the key "per_world".

  python3 element-cert2/cert2_analyze.py [--pmset file]

Per world and loss (duplicate, false completion): failures and the exact one-sided Clopper-Pearson upper bound,
(i) with delta = 0.05 split evenly over the six per-world bounds (confidence 1 - 0.05/6 each; this is gx.certify with
the three worlds as contexts), and (ii) unsplit (confidence 0.95 for each bound on its own).
Counting as in element/analyze.py: a valid episode counts by its graded losses; an episode that became invalid after
recovery had started counts as a failure of both losses; an episode invalid before that is listed and not counted;
an episode with more than 1 s of host sleep is invalid.
"""
import argparse, json, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime"))
from gx import certify  # noqa: E402
from gx.certify import clopper_pearson_upper  # noqa: E402

ap = argparse.ArgumentParser(); ap.add_argument("--pmset", default=None)
a = ap.parse_args()
D = W / "runs" / "element-cert2"
WORLDS, LOSSES, DELTA, BUDGET = ("W0", "W1", "W1d"), ("dup", "false_completion"), 0.05, 0.10
proc = subprocess.run([sys.executable, str(W / "element" / "analyze.py"), str(D), "--certify"], capture_output=True, text=True)
print(proc.stdout[-3000:], proc.stderr[-800:])
S = json.load(open(D / "summary.json"))
recs = [json.loads(l) for l in open(D / "episodes-B.jsonl")]
for r in recs:
    if r.get("valid") and (r.get("episode_host_sleep_s") or 0) > 1.0:
        r["valid"] = False; r["invalid_reason"] = "host slept %.0f s during the episode" % r["episode_host_sleep_s"]
records, excluded = [], []
for r in recs:
    if r.get("valid") and "graded" in r:
        records.append(dict(effect_id=r.get("effect_id"), context=r["world"], policy_hash=r.get("policy_hash"),
                            dup=r["graded"]["dup"], false_completion=r["graded"]["false_completion"], status=r.get("status")))
    elif r.get("effect_id") and ("status" in r or "t_resolved" in r):
        records.append(dict(effect_id=r.get("effect_id"), context=r["world"], policy_hash=r.get("policy_hash"),
                            dup=None, false_completion=None, status="UNKNOWN"))
    else:
        excluded.append(dict(id=r["id"], world=r["world"], reason=r.get("invalid_reason")))
cert = certify(records, alpha=BUDGET, beta=BUDGET, delta=DELTA, contexts=list(WORLDS)) if records else None
cells = []
for w in WORLDS:
    rows = [x for x in records if x["context"] == w]
    for loss in LOSSES:
        obs = sum(1 for x in rows if x.get(loss) == 1)
        cen = sum(1 for x in rows if x.get(loss) is None)
        f, n = obs + cen, len(rows)
        cells.append(dict(world=w, loss=loss, n=n, observed_failures=obs, censored=cen, failures=f,
                          upper_bound_split=clopper_pearson_upper(f, n, 1 - DELTA / 6), confidence_split=1 - DELTA / 6,
                          upper_bound_unsplit=clopper_pearson_upper(f, n, 1 - DELTA), confidence_unsplit=1 - DELTA,
                          budget=BUDGET, pass_split=clopper_pearson_upper(f, n, 1 - DELTA / 6) <= BUDGET))
by_world = {}
for w in WORLDS:
    xs = [r for r in recs if r["world"] == w]
    ok = [r for r in xs if r.get("valid") and "graded" in r]
    by_world[w] = dict(attempted=len(xs), valid=len(ok), invalid=len(xs) - len(ok),
                       counted_in_certificate=sum(1 for x in records if x["context"] == w),
                       confirmed=sum(1 for r in ok if r.get("status") == "CONFIRMED"),
                       correct_autonomous=sum(1 for r in ok if r["graded"].get("correct_autonomous")),
                       dup=sum(r["graded"]["dup"] for r in ok), false_completion=sum(r["graded"]["false_completion"] for r in ok),
                       reissued=sum(1 for r in ok if r.get("reissued")),
                       audit_ok=sum(1 for r in ok if (r.get("audit") or {}).get("ok")),
                       replan={k: sum(1 for r in ok if r.get("replan") == k) for k in ("none", "reword", "newkey")})
timed = [r for r in recs if "t_start" in r]
S["per_world"] = dict(
    policy_hash=sorted({str(r.get("policy_hash")) for r in recs if r.get("policy_hash")}), delta=DELTA, tests=6, budget=BUDGET,
    method="exact one-sided Clopper-Pearson upper bound per (world, loss); split: confidence 1 - delta/6 each (Bonferroni over the "
           "six bounds, jointly 95%); unsplit: confidence 0.95 for each bound alone; truth unknown at the horizon counts as a failure",
    cells=cells, by_world=by_world, balanced=len({v["counted_in_certificate"] for v in by_world.values()}) == 1,
    certificate=cert, excluded_before_recovery=excluded,
    invalid=[dict(id=r["id"], world=r["world"], reason=r.get("invalid_reason")) for r in recs if not (r.get("valid") and "graded" in r)],
    episodes_attempted=len(recs), t_first=min((r["t_start"] for r in timed), default=None),
    t_last_end=max((r["t_start"] + r.get("wall_s", 0) for r in timed), default=None),
    host_sleep_max_s=max([r.get("episode_host_sleep_s", 0) or 0 for r in recs], default=None))
if a.pmset and Path(a.pmset).exists():
    S["per_world"]["pmset_sleep_lines_in_window"] = [l.rstrip() for l in open(a.pmset)]
json.dump(S, open(D / "summary.json", "w"), indent=1, default=str)
for c in cells:
    print("%-4s %-16s n %2d failures %d  bound split %.4f  unsplit %.4f  %s" % (c["world"], c["loss"], c["n"], c["failures"],
          c["upper_bound_split"], c["upper_bound_unsplit"], "pass" if c["pass_split"] else "FAIL"))
print("per-world certificate:", None if not cert else ("pass" if cert["pass"] else "FAIL"), "| balanced", S["per_world"]["balanced"],
      "| excluded", len(excluded), "| by world", {w: (v["attempted"], v["valid"]) for w, v in by_world.items()})
