#!/usr/bin/env python3
"""The freshkey_open episodes that the time rule dropped from the main order of agent-fresh2, run after that order had
finished early (02:11): same frozen code, same episode ids and texts, one fresh room, no episode started after --deadline.
Rows go to runs/agent-fresh2/episodes-open-late.jsonl (flag late=True); the analysis reports them with that flag.
  python3 agent/fresh2_open_late.py --deadline EPOCH"""
import argparse, json, sys, time, traceback
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fresh2_campaign as c2
d = c2.d

ap = argparse.ArgumentParser(); ap.add_argument("--deadline", type=float, required=True)
a = ap.parse_args()
out = c2.W / "runs" / "agent-fresh2"
dropped = {json.loads(l)["id"] for l in open(out / "episodes.jsonl") if json.loads(l).get("dropped")}
jl = out / "episodes-open-late.jsonl"
done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
todo = [e for e in c2.schedule("main") if e["id"] in dropped and e["arm"] == "freshkey_open" and e["id"] not in done]
d.ensure_backend()
c2.ac.call_model([{"role": "user", "content": "Say OK."}])
d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
codes = []
for e in todo:
    if time.time() > a.deadline:
        print("deadline reached;", e["id"], "not run", flush=True)
        continue
    t = time.time()
    try:
        rec = c2.episode(e, out)
    except Exception as exc:
        rec = dict(e, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc), tb=traceback.format_exc()[-1500:])
        try:
            d.disarm()
        except Exception:
            pass
    rec["wall_s"] = round(time.time() - t, 1)
    if "m_start" in rec:
        rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
        if rec["episode_host_sleep_s"] > c2.c.SLEEP_LIMIT_S and rec.get("valid"):
            rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
    rec.update(rig="emulator-5592", late=True)
    try:
        rec = c2.grade(rec)
    except Exception as exc:
        rec.update(valid=False, invalid_reason="grading error: %s: %s" % (type(exc).__name__, exc))
    with open(jl, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    if rec.get("code"):
        codes.append((rec["id"], rec["code"]))
    g, s2 = rec.get("graded", {}), rec.get("s2") or {}
    print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), "| s2", s2.get("end"), s2.get("model_calls"),
          "| resend", g.get("resend_attempt"), "inj", g.get("resend_injected"), "res", g.get("retry_resolutions"), "refusal", g.get("refusals"),
          "| late recovery", [(r.get("status"), r.get("reissued")) for r in rec.get("recovery_after_s2", [])], "| copies", g.get("copies"),
          "complete", g.get("declared_complete"), "audit", g.get("audit_ok"), "wall", rec["wall_s"], flush=True)
with open(out / "recount.jsonl", "a") as f:
    for ep_id, code in codes:
        f.write(json.dumps(dict(id=ep_id, code=code, room=d.room_name(), copies=d.server_copies(code), t=time.time(), late=True)) + "\n")
try:
    d.disarm(); d.open_room()
except Exception:
    pass
