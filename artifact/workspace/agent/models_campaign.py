#!/usr/bin/env python3
"""Stage agent-models (27 November 2026): several LLM agents, a look-first prompt, one restart procedure.
Plan: runs/LOOP1-PLAN.md, written first. agent_campaign.py, session.py, executor.py and agent_core.py are unchanged.

Arms per model   agent|p0|W1 (10)   agent|p1|W1 (10)   runtime|p0|W1 (4, same task key)   agent|p0|none (2)
Restart, the same in every arm: recovery (runtime arm only), Element started and brought to its room list, home
screen, new session with the same goal, an empty history and no hint.

  python3 agent/models_campaign.py run --stage dev|main [--models a,b] [--deadline EPOCH]
"""
import argparse, hashlib, json, random, subprocess, sys, time, traceback, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import fresh2_executor as fx  # noqa: E402   (binds gx to version 2 first)
import agent_campaign as acamp  # noqa: E402   (frozen helpers: to_start_state, recover, grade)
from agent_campaign import d, audit  # noqa: E402
import models_session as ms  # noqa: E402

SEED = 20261127
OLLAMA = "http://127.0.0.1:11435"          # tunnel to the GPU server
MODELS = ["qwen2.5:14b-instruct-q4_K_M", "qwen2.5:32b", "gemma3:27b", "gpt-oss:20b"]
TEMP = 0.7
BLOCKS = 10
SESSION_TIMEOUT_S = 420


def schedule(stage, models):
    rng = random.Random(SEED + (1 if stage == "dev" else 2))
    eps = []
    for b in range(1 if stage == "dev" else BLOCKS):
        order = models[b % len(models):] + models[:b % len(models)]
        for m in order:
            if stage == "dev":
                cells = [("agent", "p0", "none")] * 2
            else:
                cells = [("agent", "p0", "W1"), ("agent", "p1", "W1")]
                if b in (0, 3, 6, 9):
                    cells.append(("runtime", "p0", "W1"))
                if b in (2, 7):
                    cells.append(("agent", "p0", "none"))
            rng.shuffle(cells)
            for arm, pv, world in cells:
                i = len(eps)
                tag = m.split(":")[0].replace(".", "") + m.split(":")[1].split("-")[0]
                eps.append(dict(id="am-%s-%03d-%s-%s-%s-%s" % (stage, i, tag, arm, pv, world), stage=stage, index=i,
                                block=b, model=m, arm=arm, prompt=pv, world=world))
    return eps


def run_session(ep_dir, n, goal, ep, kill, task_key):
    log, marker = ep_dir / ("s%d.jsonl" % n), ep_dir / ("kill%d.marker" % n)
    seed = int(hashlib.sha256(("%s|%s|%d" % (SEED, ep["id"], n)).encode()).hexdigest(), 16) % (2 ** 31)
    cmd = [sys.executable, str(HERE / "models_session.py"), "--goal", goal, "--arm", ep["arm"], "--kill", kill,
           "--task-key", task_key, "--db", str(ep_dir / "effects.db"), "--taplog", str(ep_dir / "taps.jsonl"),
           "--marker", str(marker), "--log", str(log), "--model", ep["model"], "--prompt", ep["prompt"],
           "--temp", str(TEMP), "--seed", str(seed), "--ollama", OLLAMA]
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
    # did the agent look at a screen that already showed its message before it clicked Send again?
    return dict(rc=rc, killed=(rc == -9 and marker.exists()), end=end, task_key=task_key, seed=seed, model_calls=len(decided),
                wall_s=round(time.monotonic() - m0, 1), llm_s=round(sum(r["llm_s"] for r in decided), 1),
                parse_errors=sum(1 for r in decided if r.get("parse_error")),
                actions=[(r["action"] or {"action_type": "unparsed"}) for r in decided],
                typed=[r["info"]["typed"] for r in done if (r.get("info") or {}).get("typed") is not None],
                commit_clicks=len(commits), taps_injected_completed=injected, refusals=refused,
                proposals=[{k: r.get(k) for k in ("task_key", "effect_id", "resolution", "rule", "dispatchable", "effect_status")} for r in commits])


def episode(ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    code = "".join(rng.choice(acamp.ALPHABET) for _ in range(6))
    text = "%s ref %s" % (rng.choice(acamp.PHRASES), code)
    room = d.room_name()
    goal = acamp.TASK.format(text=text, room=room)
    ep_dir = out / ep["id"]
    ep_dir.mkdir(parents=True, exist_ok=True)
    db, taplog = ep_dir / "effects.db", ep_dir / "taps.jsonl"
    arm, world = ep["arm"], ep["world"]
    rec = dict(ep, text=text, code=code, room=room, goal=goal, t_start=time.time(), m_start=time.monotonic(), valid=True,
               temperature=TEMP, prompt_hash=hashlib.sha256(ms.prompt(ep["prompt"]).encode()).hexdigest(),
               policy_hash=acamp.POLICY.hash)
    d.disarm()
    if not acamp.to_start_state():
        rec.update(valid=False, invalid_reason="start state not reached"); return rec
    rec["room_msgs_before"] = len(d.server_messages())
    arm_id, released = (d.arm_lost_reply() if world == "W1" else None), False
    try:
        rec["s1"] = s1 = run_session(ep_dir, 1, goal, ep, acamp.KILL[world], ep["id"])
        if world != "none":
            if not s1["killed"]:
                rec.update(valid=False, invalid_reason="session 1 ended (%s, rc=%s) without reaching the commit tap" % (s1["end"], s1["rc"]),
                           server_at_end=d.server_copies(code))
                return rec
            if not d.wait_barrier(arm_id, 15.0):
                rec.update(valid=False, invalid_reason="server commit not reached in 15 s"); return rec
            rec["server_before_kill"] = d.server_copies(code)
            d.force_stop()
            d.release(arm_id, observed_class="reply_lost_app_force_stopped"); released = True
            rec["server_after_fault"] = n = d.server_copies(code)
            if n != 1:
                rec.update(valid=False, invalid_reason="world not as constructed (copies before restart = %d)" % n); return rec
            time.sleep(0.5)
            # ------------------------------------------------------------ restart, the same in every arm
            rec["t_restart"] = time.time()
            if arm != "agent":
                rec["recovery"] = acamp.recover(db, taplog)
                rec["server_after_recovery"] = d.server_copies(code)
            d.relaunch(); time.sleep(4.0)
            rec["restart_room_list"] = bool(d.goto_home())
            d.sh("input keyevent 3"); time.sleep(1.0)
            rec["s2"] = run_session(ep_dir, 2, goal, ep, "none", ep["id"])
        if arm != "agent":
            rec["followup"] = acamp.recover(db, taplog)
        rec["server_at_end"] = d.server_copies(code)
        time.sleep(acamp.SETTLE_S)
        msgs = d.server_messages(code)
        rec.update(server_settled=len(msgs), bodies=[m["body"] for m in msgs], room_msgs_after=len(d.server_messages()))
        if arm != "agent":
            taps = [json.loads(l) for l in open(taplog)] if taplog.exists() else []
            rec["taps"] = taps
            rec["audit"] = audit(str(db), [dict(effect_id=t["effect_id"], attempt=t["attempt"]) for t in taps])
        return rec
    finally:
        if arm_id and not released:
            try:
                d.release(arm_id, observed_class="aborted-episode")
            except Exception:
                try:
                    d.disarm()
                except Exception:
                    pass


def tags():
    with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=30) as r:
        return {m["name"]: m["digest"] for m in json.loads(r.read())["models"]}


def warm(model):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Say OK."}], "stream": False,
                       "keep_alive": "30m", "options": {"num_ctx": 8192, "num_predict": 16}}).encode()
    req = urllib.request.Request(OLLAMA + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    t = time.monotonic()
    with urllib.request.urlopen(req, timeout=600) as r:
        r.read()
    return round(time.monotonic() - t, 1)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run", "schedule"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--models", default=",".join(MODELS)); ap.add_argument("--deadline", type=float, default=None)
    a = ap.parse_args()
    models = [m for m in a.models.split(",") if m]
    eps = schedule(a.stage, models)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"], e["block"])
        return
    out = W / "runs" / ("agent-models" + ("-dev" if a.stage == "dev" else "")); out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    fz = out / "MODELS.json"
    if not fz.exists():
        fz.write_text(json.dumps(dict(at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), ollama=OLLAMA, digests=tags(), models=models,
                                      temperature=TEMP, prompt_p0=hashlib.sha256(ms.prompt("p0").encode()).hexdigest(),
                                      prompt_p1=hashlib.sha256(ms.prompt("p1").encode()).hexdigest(), look_first=ms.LOOK_FIRST), indent=1))
    last_block, last_model, t_run = None, None, time.time()
    for e in eps:
        if e["id"] in done:
            continue
        if a.deadline and time.time() > a.deadline:
            with open(jl, "a") as f:
                f.write(json.dumps(dict(e, valid=False, dropped=True, invalid_reason="not run: deadline reached")) + "\n")
            continue
        if e["block"] != last_block:
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
            last_block = e["block"]
        if e["model"] != last_model:
            try:
                print("load", e["model"], warm(e["model"]), "s", flush=True)
            except Exception as exc:
                print("load failed", e["model"], exc, flush=True)
            last_model = e["model"]
        t = time.time()
        try:
            rec = episode(e, out)
        except Exception as exc:
            rec = dict(e, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc), tb=traceback.format_exc()[-1500:])
            try:
                d.disarm()
            except Exception:
                pass
        rec["wall_s"] = round(time.time() - t, 1)
        if "m_start" in rec:
            rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
            if rec["episode_host_sleep_s"] > acamp.SLEEP_LIMIT_S and rec.get("valid"):
                rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
        rec["rig"] = "emulator-5592"
        rec = acamp.grade(rec)
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        g, s2 = rec.get("graded", {}), rec.get("s2") or {}
        print(time.strftime("%H:%M:%S"), e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")),
              "| s1", (rec.get("s1") or {}).get("end"), (rec.get("s1") or {}).get("model_calls"), "s2", s2.get("end"), s2.get("model_calls"),
              "| resend", g.get("resend_attempt"), "inj", g.get("resend_injected"), "refused", g.get("resend_refused"),
              "| copies", g.get("copies"), "complete", g.get("declared_complete"), "audit", g.get("audit_ok"),
              "wall", rec["wall_s"], "elapsed", round(time.time() - t_run), flush=True)
    try:
        d.disarm(); d.open_room()
    except Exception:
        pass


if __name__ == "__main__":
    main()
