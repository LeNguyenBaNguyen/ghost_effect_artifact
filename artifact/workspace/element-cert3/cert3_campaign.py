#!/usr/bin/env python3
"""Extension of the per-world certification of the frozen Element policy: 45 more trajectories in each of W0, W1, W1d
(stage element-cert3; plan in runs/CERT3-PLAN.md, written before the first episode). Same code path as element-cert2,
new seed (20261125 + 34), new ids.

Original header of element-cert2/cert2_campaign.py:
Per-world certification of the frozen Element policy: 51 trajectories in each of W0, W1, W1d (stage element-cert2).

A wrapper around element/campaign.py (frozen; imported, not changed): the same adapter, policy (hash a80e0d0c811b),
runtime (runtime/, version 1), scripted agent, episode construction, validity checks and grading as runs/element-cert.
Only the plan differs: round-robin blocks of one episode per world (shuffled inside the block, seed 20261125 + 14), so
that an early stop leaves the worlds balanced; the replan variant cycles none / reword / newkey within each world, as in
the first certification. A fresh room every 12 episodes, as there.

  python3 element-cert2/cert2_campaign.py [--per-world 51] [--deadline EPOCH]     # no block starts after the deadline
"""
import argparse, json, random, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "element"))
import campaign as C  # noqa: E402   (element/campaign.py; puts runtime/ on the path itself)
d = C.d
WORLDS = ("W0", "W1", "W1d")


def schedule(per_world):
    rng = random.Random(C.SEED + 34)
    eps = []
    for b in range(per_world):
        block = list(WORLDS)
        rng.shuffle(block)
        for w in block:
            i = len(eps)
            eps.append(dict(arm="runtime", world=w, replan=("none", "reword", "newkey")[b % 3], block=b,
                            id="el-cert3-%03d-runtime-%s" % (i, w), stage="cert3", index=i))
    return eps


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--per-world", type=int, default=45); ap.add_argument("--deadline", type=float, default=None)
    ap.add_argument("--reset-every", type=int, default=12)
    a = ap.parse_args()
    out = W / "runs" / "element-cert3"; out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes-B.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    n, last_block = 0, None
    for e in schedule(a.per_world):
        if e["id"] in done:
            continue
        if e["block"] != last_block:
            if a.deadline and time.time() > a.deadline:
                print("deadline reached before block %d; stopping with the worlds balanced" % e["block"], flush=True)
                break
            last_block = e["block"]
        if n % a.reset_every == 0:
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
        n += 1
        t = time.time()
        try:
            rec = C.episode(e, out)
        except Exception as exc:
            rec = dict(e, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc), tb=traceback.format_exc()[-1000:])
            try:
                d.disarm()
            except Exception:
                pass
        rec["wall_s"] = round(time.time() - t, 1)
        if "m_start" in rec:
            rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
        rec["rig"] = "emulator-5592"
        rec = C.grade(rec)
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        g = rec.get("graded", {})
        print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"), rec.get("reason", ""),
              "replan", (rec.get("replan_result") or {}).get("resolution"), "| server", rec.get("server_at_horizon"), rec.get("server_settled"),
              "| dup", g.get("dup"), "fc", g.get("false_completion"), "auto", g.get("correct_autonomous"),
              "t", rec.get("t_resolved") and round(rec["t_resolved"], 1), "wall", rec["wall_s"], flush=True)
    try:
        d.disarm(); d.open_room()
    except Exception:
        pass


if __name__ == "__main__":
    main()
