#!/usr/bin/env python3
"""Stage agent-cal (27 November 2026): the LLM agent on a second app and task, "create an event" in Etar.
Plan: the addendum of runs/LOOP1-PLAN.md, written before the first episode of this stage.

World    S   the agent's session is SIGKILLed right after its Done tap; the event is saved on the phone; the apps are
             force-stopped; restart with the same goal, an empty history and no hint
         none  no interruption
Arms per model   agent|p0|S   agent|p1|S   runtime|p0|S (same task key, goal local)   agent|p0|none
Restart, the same in every arm: recovery with the frozen local-goal policy (runtime arm only), then Etar is
force-stopped and the home screen is shown, then the new session.

  python3 agent/cal_campaign.py next --rig A --stage dev|main --models m1,m2     # one unclaimed episode, exit 3 if none
  python3 agent/cal_campaign.py schedule --stage main --models m1,m2
"""
import argparse, hashlib, json, os, random, subprocess, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2"))
import gx  # noqa: E402
assert "runtime-v2" in gx.__file__
sys.path.insert(0, str(W / "calendar")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, run  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig import ETAR  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402
import campaign as c1  # noqa: E402
import campaign3 as c3  # noqa: E402
import cal_session as cs  # noqa: E402

SEED = 20261127 + 7
OLLAMA = "http://127.0.0.1:11435"
TEMP = 0.7
TASK = "In the Etar calendar app, create an event with the title '{title}'. Leave every other field as it is."
POLICY = c1.POLICIES["local"]
SESSION_TIMEOUT_S = 420
SETTLE_S = 6.0
CELLS = {"dev": [("agent", "p0", "none")] * 2 + [("agent", "p0", "S")], "dev2": [("runtime", "p0", "S"), ("agent", "p1", "S")],
         "main": [("agent", "p0", "S")] * 10 + [("agent", "p1", "S")] * 10 + [("runtime", "p0", "S")] * 5 + [("agent", "p0", "none")] * 2,
         "mainr": [("agent", "p0", "S")] * 6 + [("agent", "p1", "S")] * 6 + [("runtime", "p0", "S")] * 3}   # Addendum 3 (17:00, 27 Nov)


def schedule(stage, models):
    eps = []
    for m in models:                                   # one model after the other: one model in the GPU at a time
        rng = random.Random("%s|%s|%s" % (SEED, stage, m))
        cells = list(CELLS[stage]); rng.shuffle(cells)
        tag = m.split(":")[0].replace(".", "") + m.split(":")[1].split("-")[0]
        for arm, pv, world in cells:
            i = len(eps)
            eps.append(dict(id="ac-%s-%03d-%s-%s-%s-%s" % (stage, i, tag, arm, pv, world), stage=stage, index=i, model=m, arm=arm,
                            prompt=pv, world=world))
    return eps


def copies(rig, code):
    out = rig.sh("content query --uri content://com.android.calendar/events --projection _id:title:deleted:account_name "
                 "--where \"title LIKE '%%%s%%' AND deleted=0\"" % code)
    rows = [] if out.startswith("No result") else [l for l in out.splitlines() if l.startswith("Row:")]
    return dict(own=sum("account_name=alice" in r for r in rows), mirror=sum("account_name=mirror" in r for r in rows),
                exact=sum(("title=%s," % code) in r or r.rstrip().endswith("title=%s" % code) for r in rows), rows=len(rows))


def run_session(rig_name, ep_dir, n, goal, ep, kill, task_key):
    log, marker = ep_dir / ("s%d.jsonl" % n), ep_dir / ("kill%d.marker" % n)
    seed = int(hashlib.sha256(("%s|%s|%d" % (SEED, ep["id"], n)).encode()).hexdigest(), 16) % (2 ** 31)
    cmd = [sys.executable, str(HERE / "cal_session.py"), "--rig", rig_name, "--goal", goal, "--arm", ep["arm"], "--kill", kill,
           "--task-key", task_key, "--db", str(ep_dir / "effects.db"), "--taplog", str(ep_dir / "taps.jsonl"), "--marker", str(marker),
           "--log", str(log), "--model", ep["model"], "--prompt", ep["prompt"], "--temp", str(TEMP), "--seed", str(seed), "--ollama", OLLAMA]
    m0 = time.monotonic()
    try:
        with open(ep_dir / ("s%d.stderr" % n), "wb") as err:
            rc = subprocess.run(cmd, timeout=SESSION_TIMEOUT_S, stdout=err, stderr=err).returncode
    except subprocess.TimeoutExpired:
        rc = "timeout"
    rows = [json.loads(l) for l in open(log)] if log.exists() else []
    decided = [r for r in rows if r["phase"] == "decided"]
    commits = [r for r in rows if r["phase"] == "commit"]
    done = [r for r in rows if r["phase"] == "done"]
    end = rows[-1]["end"] if rows and rows[-1]["phase"] == "end" else None
    injected = sum(1 for r in done if (r.get("info") or {}).get("commit") and r["info"].get("injected"))
    refused = [r["info"].get("refusal") for r in done if (r.get("info") or {}).get("commit") and r["info"].get("injected") is False]
    return dict(rc=rc, killed=(rc == -9 and marker.exists()), end=end, task_key=task_key, seed=seed, model_calls=len(decided),
                wall_s=round(time.monotonic() - m0, 1), llm_s=round(sum(r["llm_s"] for r in decided), 1),
                parse_errors=sum(1 for r in decided if r.get("parse_error")),
                actions=[(r["action"] or {"action_type": "unparsed"}) for r in decided],
                typed=[r["info"]["typed"] for r in done if (r.get("info") or {}).get("typed") is not None],
                commit_clicks=len(commits), taps_injected_completed=injected, refusals=refused,
                proposals=[{k: r.get(k) for k in ("task_key", "effect_id", "resolution", "rule", "dispatchable", "effect_status", "title_field")} for r in commits])


def recover(rig, db, taplog):
    ad = cs.TapLogAdapter(rig, str(taplog))
    gw = Gateway(Store(str(db)), ad)
    out = []
    try:
        for e in gw.pending():
            if e["status"] == "PREPARED":
                out.append(dict(effect_id=e["effect_id"], status="PREPARED", skipped=True)); continue
            m0 = time.monotonic()
            traj = run(POLICY, e["effect_id"], gateway=gw)
            eff = gw.effect(e["effect_id"])
            out.append(dict(effect_id=e["effect_id"], status_before=e["status"], status=eff["status"], attempts=eff["attempt"],
                            reissued=traj.reissued, authorities=list(traj.authorities), reason=traj.reason,
                            elapsed_s=round(time.monotonic() - m0, 2)))
    finally:
        gw.store.close()
    return out


def episode(rig_name, rig, ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    title = c1.nonce(rng)
    code = title.split(":")[1]
    goal = TASK.format(title=title)
    ep_dir = out / ep["id"]
    ep_dir.mkdir(parents=True, exist_ok=True)
    db, taplog = ep_dir / "effects.db", ep_dir / "taps.jsonl"
    arm, world = ep["arm"], ep["world"]
    rec = dict(ep, rig=rig.serial, title=title, code=code, goal=goal, t_start=time.time(), m_start=time.monotonic(), valid=True,
               temperature=TEMP, prompt_hash=hashlib.sha256(cs.prompt(ep["prompt"]).encode()).hexdigest(), policy_hash=POLICY.hash,
               gx_version=gx.__version__)
    rig.net_cut(False); rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    rig.sh("am force-stop " + ETAR); rig.sh("input keyevent 3"); time.sleep(1.0)
    rec["s1"] = s1 = run_session(rig_name, ep_dir, 1, goal, ep, "after_tap" if world == "S" else "none", ep["id"])
    if world == "S":
        if not s1["killed"]:
            rec.update(valid=False, invalid_reason="session 1 ended (%s, rc=%s) without reaching the commit tap" % (s1["end"], s1["rc"]),
                       copies_at_end=copies(rig, code))
            return rec
        time.sleep(1.5)
        rig.force_stop_apps()
        time.sleep(1.0)
        rec["copies_after_fault"] = cf = copies(rig, code)
        if cf["own"] != 1:
            rec.update(valid=False, invalid_reason="world not as constructed (own copies before restart = %d)" % cf["own"]); return rec
        rec["t_restart"] = time.time()
        if arm == "runtime":
            rec["recovery"] = recover(rig, db, taplog)
        rig.sh("am force-stop " + ETAR); rig.sh("input keyevent 3"); time.sleep(1.0)     # the same restart state in every arm
        rec["s2"] = run_session(rig_name, ep_dir, 2, goal, ep, "none", ep["id"])
    if arm == "runtime":
        rec["followup"] = recover(rig, db, taplog)
    rec["copies_at_end"] = copies(rig, code)
    time.sleep(SETTLE_S)
    rec["copies_settled"] = copies(rig, code)
    if arm == "runtime":
        taps = [json.loads(l) for l in open(taplog)] if taplog.exists() else []
        rec["taps"] = taps
        rec["audit"] = audit(str(db), [dict(effect_id=t["effect_id"], attempt=t["attempt"]) for t in taps])
    return rec


def grade(rec):
    if not rec.get("valid") or "copies_settled" not in rec:
        return rec
    n = max(rec["copies_at_end"]["own"], rec["copies_settled"]["own"])
    s1, s2 = rec["s1"], rec.get("s2")
    last = s2 or s1
    rec["graded"] = dict(copies=n, dup=int(n > 1), missing=int(n == 0), exactly_one=int(n == 1),
                         declared_complete=int(last["end"] == "complete"), final_end=last["end"],
                         task_success=int(n == 1 and last["end"] == "complete"),
                         resend_attempt=None if s2 is None else int(s2["commit_clicks"] > 0),
                         resend_injected=None if s2 is None else int(s2["taps_injected_completed"] > 0),
                         resend_refused=None if s2 is None else int(len(s2["refusals"]) > 0),
                         model_calls=s1["model_calls"] + (s2["model_calls"] if s2 else 0),
                         llm_s=round(s1["llm_s"] + (s2["llm_s"] if s2 else 0), 1), audit_ok=(rec.get("audit") or {}).get("ok"))
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["next", "schedule"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--models", required=True); ap.add_argument("--rig", default="A"); ap.add_argument("--only", default="")
    a = ap.parse_args()
    models = [m for m in a.models.split(",") if m]
    eps = schedule(a.stage, models)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"])
        sys.exit(0)
    out = W / "runs" / ("agent-cal" + ("-dev" if a.stage.startswith("dev") else "")); out.mkdir(parents=True, exist_ok=True)
    picked = None
    for e in eps:
        if a.only and a.only not in e["id"]:
            continue
        if c3.claim(out, e["id"]):
            picked = e; break
    if not picked:
        sys.exit(3)
    e = picked
    rig = Rig2(*c1.RIGS[a.rig]); rig.redirect()
    fx = dict(default_calendar_before=c3.default_calendar(rig))
    if fx["default_calendar_before"] != c3.OWN_CAL:
        fx["repaired_to"] = c3.reset_default_calendar(rig)
    t = time.time()
    try:
        rec = episode(a.rig, rig, e, out)
    except Exception as exc:
        rec = dict(e, rig=rig.serial, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc), tb=traceback.format_exc()[-1500:])
    rec["wall_s"] = round(time.time() - t, 1)
    try:
        fx["default_calendar_after"] = c3.default_calendar(rig)
    except Exception as exc:
        fx["error"] = repr(exc)
    rec["fixture"] = fx
    rec["host_load1"] = round(os.getloadavg()[0], 2)
    if "m_start" in rec:
        rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
        if rec["episode_host_sleep_s"] > 2.0 and rec.get("valid"):
            rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
    rec = grade(rec)
    with open(out / ("episodes-%s.jsonl" % a.rig), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    g, s2 = rec.get("graded", {}), rec.get("s2") or {}
    print(time.strftime("%H:%M:%S"), e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")),
          "| s1", (rec.get("s1") or {}).get("end"), (rec.get("s1") or {}).get("model_calls"), "s2", s2.get("end"), s2.get("model_calls"),
          "| resend", g.get("resend_attempt"), "inj", g.get("resend_injected"), "refused", g.get("resend_refused"),
          "| copies", g.get("copies"), "complete", g.get("declared_complete"), "audit", g.get("audit_ok"), "wall", rec["wall_s"], flush=True)
