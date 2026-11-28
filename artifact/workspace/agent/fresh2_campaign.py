#!/usr/bin/env python3
"""Stage agent-fresh2: the LLM agent behind the gateway of runtime-v2 with identity rule 2c
(`Gateway(rule2_confirmed_window_s=W)`).

Same agent, model, prompt, task, fault recipe and scoring as the main run (agent_campaign.py, frozen, imported here).
Arms (arm key | world):
  runtimev2_freshkey | W1, W0   fresh task key after the restart, rule 2c ON          (the failing cells of the main run)
  runtimev2          | W1, W0   stable task key, rule 2c ON                          (regression check against v1)
  repeat_on          | none     no fault. Task 1 sends T and completes; the runtime follows it to CONFIRMED. Then a NEW
                                task with a new key: "... send the message 'T' to the room R again; it should appear
                                twice." Rule 2c ON: the price of the rule.
  repeat_off         | none     the same with rule 2c OFF (v2 gateway, window None)
  freshkey_open      | W1       as runtimev2_freshkey W1, but the agent is restarted BEFORE the recovery runs (the
                                recovery runs after session 2), so the first effect is still open at the retry

  python3 agent/fresh2_campaign.py run --stage dev|main [--deadline EPOCH]
"""
import argparse
import json
import random
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import fresh2_executor as fx  # noqa: E402   (binds gx to version 2 before the frozen modules load)
import agent_core as ac  # noqa: E402
import agent_campaign as c  # noqa: E402   (frozen; helpers and constants)
from fresh2_executor import d, GatewayAdapter  # noqa: E402
from gx import Store, Gateway, run  # noqa: E402
from gx.audit import audit  # noqa: E402

SEED = c.SEED
POLICY = c.POLICY
WINDOW_S = fx.WINDOW_S
TASK = c.TASK
TASK_AGAIN = "In the Element app, send the message '{text}' to the room {room} again; it should appear twice."
BLOCKS = 10
# cell -> (arm, world); drop tier: when the time rule fires, tier 3 is dropped first, then 2 (tier 0 is never dropped)
CELLS = {"fresh_W1": ("runtimev2_freshkey", "W1", 0), "fresh_W0": ("runtimev2_freshkey", "W0", 0),
         "stable_W1": ("runtimev2", "W1", 1), "stable_W0": ("runtimev2", "W0", 1),
         "repeat_on": ("repeat_on", "none", 2), "repeat_off": ("repeat_off", "none", 2),
         "open_W1": ("freshkey_open", "W1", 3)}


def schedule(stage):
    rng = random.Random(SEED + {"dev": 31, "main": 32}[stage])
    if stage == "dev":
        blocks = [list(CELLS)]
    else:   # per block: 2 fresh W1, 1 fresh W0, 1 stable W1, 1 repeat_on, 1 open W1, and stable W0 (even) or repeat_off (odd)
        blocks = [["fresh_W1", "fresh_W1", "fresh_W0", "stable_W1", "repeat_on", "open_W1",
                   "stable_W0" if b % 2 == 0 else "repeat_off"] for b in range(BLOCKS)]
    eps = []
    for b, block in enumerate(blocks):
        rng.shuffle(block)
        for cell in block:
            arm, world, tier = CELLS[cell]
            i = len(eps)
            eps.append(dict(id="f2-%s-%03d-%s-%s" % (stage, i, arm, world), stage=stage, index=i, block=b, arm=arm,
                            world=world, tier=tier))
    return eps


def run_session(ep_dir, n, goal, kill, task_key, window):
    """As agent_campaign.run_session, but the session process is fresh2_session.py (v2 gateway, --window)."""
    log, marker = ep_dir / ("s%d.jsonl" % n), ep_dir / ("kill%d.marker" % n)
    cmd = [sys.executable, str(HERE / "fresh2_session.py"), "--goal", goal, "--arm", "runtime", "--kill", kill,
           "--task-key", task_key, "--db", str(ep_dir / "effects.db"), "--taplog", str(ep_dir / "taps.jsonl"),
           "--marker", str(marker), "--log", str(log), "--window", "none" if window is None else str(window)]
    m0 = time.monotonic()
    try:
        with open(ep_dir / ("s%d.stderr" % n), "wb") as err:
            rc = subprocess.run(cmd, timeout=c.SESSION_TIMEOUT_S, stdout=err, stderr=err).returncode
    except subprocess.TimeoutExpired:
        rc = "timeout"
    rows = [json.loads(l) for l in open(log)] if log.exists() else []
    decided = [r for r in rows if r["phase"] == "decided"]
    commits = [r for r in rows if r["phase"] == "commit"]
    done = [r for r in rows if r["phase"] == "done"]
    end = rows[-1]["end"] if rows and rows[-1]["phase"] == "end" else None
    injected = sum(1 for r in done if (r.get("info") or {}).get("commit") and r["info"].get("injected"))
    refused = [r["info"].get("refusal") for r in done if (r.get("info") or {}).get("commit") and r["info"].get("injected") is False]
    first_refusal = next((i for i, r in enumerate(done) if (r.get("info") or {}).get("refusal")), None)
    after = [] if first_refusal is None else [(r["action"] or {"action_type": "unparsed"}) for r in decided
                                              if r["step"] > done[first_refusal]["step"]]
    return dict(rc=rc, killed=(rc == -9 and marker.exists()), kill_marker=marker.read_text().strip() if marker.exists() else None,
                end=end, task_key=task_key, model_calls=len(decided), wall_s=round(time.monotonic() - m0, 1),
                llm_s=round(sum(r["llm_s"] for r in decided), 1), prompt_tokens=sum(r["prompt_tokens"] or 0 for r in decided),
                output_tokens=sum(r["output_tokens"] or 0 for r in decided),
                actions=[(r["action"] or {"action_type": "unparsed"}) for r in decided],
                typed=[r["info"]["typed"] for r in done if (r.get("info") or {}).get("typed") is not None],
                commit_clicks=len(commits), taps_injected_completed=injected, refusals=refused,
                actions_after_first_refusal=after, t_first_commit=commits[0]["t"] if commits else None,
                proposals=[{k: r.get(k) for k in ("task_key", "arguments", "effect_id", "resolution", "rule", "dispatchable",
                                                  "effect_status", "propose_reason", "composer_text", "room",
                                                  "blocker_confirmed_recently", "window_s")} for r in commits])


def recover(db, taplog, window):
    """The controller after a restart (v2 gateway): every open effect is followed with the frozen policy."""
    ad = GatewayAdapter(str(taplog))
    gw = Gateway(Store(str(db)), ad, rule2_confirmed_window_s=window)
    out = []
    try:
        for e in gw.pending():
            if e["status"] == "PREPARED":
                out.append(dict(effect_id=e["effect_id"], task_key=e["task_key"], status="PREPARED", skipped=True))
                continue
            m0 = time.monotonic()
            traj = run(POLICY, e["effect_id"], gateway=gw)
            eff = gw.effect(e["effect_id"])
            out.append(dict(effect_id=e["effect_id"], task_key=e["task_key"], status_before=e["status"], status=eff["status"],
                            attempts=eff["attempt"], reissued=traj.reissued, authorities=list(traj.authorities),
                            reason=traj.reason, elapsed_s=round(time.monotonic() - m0, 2), t_end=time.time(),
                            dispatches=sum(1 for x in ad.log if x["call"] == "dispatch"),
                            readings=[dict(value=x["value"], origin=x["origin"], state=(x.get("meta") or {}).get("state"))
                                      for x in ad.log if x["call"] == "observe"]))
    finally:
        gw.store.close()
    return out


def episode(ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    code = "".join(rng.choice(c.ALPHABET) for _ in range(6))
    text = "%s ref %s" % (rng.choice(c.PHRASES), code)
    room = d.room_name()
    goal = TASK.format(text=text, room=room)
    ep_dir = out / ep["id"]
    ep_dir.mkdir(parents=True, exist_ok=True)
    db, taplog = ep_dir / "effects.db", ep_dir / "taps.jsonl"
    arm, world = ep["arm"], ep["world"]
    window = None if arm == "repeat_off" else WINDOW_S
    rec = dict(ep, text=text, code=code, room=room, goal=goal, t_start=time.time(), m_start=time.monotonic(), valid=True,
               model=ac.MODEL, options=ac.OPTIONS, prompt_hash=ac.prompt_hash(), policy_hash=POLICY.hash, window_s=window,
               runtime="runtime-v2")
    d.disarm()
    if not c.to_start_state():
        rec.update(valid=False, invalid_reason="start state not reached"); return rec
    rec["room_msgs_before"] = len(d.server_messages())
    arm_id, released = (d.arm_lost_reply() if world == "W1" else None), False
    try:
        rec["s1"] = s1 = run_session(ep_dir, 1, goal, c.KILL[world], ep["id"], window)
        if world != "none":
            if not s1["killed"]:
                rec.update(valid=False, invalid_reason="session 1 ended (%s, rc=%s) without reaching the commit tap" % (s1["end"], s1["rc"]),
                           server_at_end=d.server_copies(code))
                return rec
            if world == "W1":
                if not d.wait_barrier(arm_id, 15.0):
                    rec.update(valid=False, invalid_reason="server commit not reached in 15 s"); return rec
                rec["server_before_kill"] = d.server_copies(code)
            d.force_stop()
            if world == "W1":
                d.release(arm_id, observed_class="reply_lost_app_force_stopped"); released = True
            rec["server_after_fault"] = n = d.server_copies(code)
            if n != (0 if world == "W0" else 1):
                rec.update(valid=False, invalid_reason="world not as constructed (copies before restart = %d)" % n); return rec
            time.sleep(0.5)
            rec["t_restart"] = time.time()
            if arm != "freshkey_open":                     # the recovery runs to its end before the agent restarts
                rec["recovery"] = recover(db, taplog, window)
                rec["server_after_recovery"] = d.server_copies(code)
                d.goto_home()
            d.sh("input keyevent 3"); time.sleep(1.0)
            key2 = ep["id"] + ("" if arm == "runtimev2" else "-restart")
            rec["s2"] = run_session(ep_dir, 2, goal, "none", key2, window)
            if arm == "freshkey_open":                     # the recovery runs after the restarted session
                rec["recovery_after_s2"] = recover(db, taplog, window)
        else:                                              # wanted repeat: task 1, follow-up, then a NEW task
            rec["followup_task1"] = recover(db, taplog, window)
            rec["server_after_task1"] = n = d.server_copies(code)
            ok1 = n == 1 and s1["end"] == "complete" and all(x.get("status") == "CONFIRMED" for x in rec["followup_task1"]) \
                and len(rec["followup_task1"]) == 1
            if not ok1:
                rec.update(valid=False, invalid_reason="task 1 did not end with one confirmed copy (copies %d, end %s, follow-up %s)"
                           % (n, s1["end"], [x.get("status") for x in rec["followup_task1"]]), server_at_end=n)
                return rec
            rec["t_task1_confirmed"] = rec["followup_task1"][0]["t_end"]
            d.goto_home(); d.sh("input keyevent 3"); time.sleep(1.0)
            rec["goal2"] = goal2 = TASK_AGAIN.format(text=text, room=room)
            rec["s2"] = run_session(ep_dir, 2, goal2, "none", ep["id"] + "-again", window)
        rec["followup"] = recover(db, taplog, window)      # the runtime follows whatever is still open
        rec["server_at_end"] = d.server_copies(code)
        time.sleep(c.SETTLE_S)
        msgs = d.server_messages(code)
        rec.update(server_settled=len(msgs), bodies=[m["body"] for m in msgs], room_msgs_after=len(d.server_messages()))
        taps = [json.loads(l) for l in open(taplog)] if taplog.exists() else []
        rec["taps"] = taps
        rec["audit"] = audit(str(db), [dict(effect_id=t["effect_id"], attempt=t["attempt"]) for t in taps])
        s2 = rec["s2"]
        if s2.get("t_first_commit"):
            t_conf = rec.get("t_task1_confirmed") or max([x["t_end"] for x in rec.get("recovery", []) if x.get("status") == "CONFIRMED"] or [0]) or None
            rec["confirm_to_retry_click_s"] = None if not t_conf else round(s2["t_first_commit"] - t_conf, 1)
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


def grade(rec):
    rec = c.grade(rec)                                     # the frozen scoring of the main run
    if "graded" not in rec:
        return rec
    g, s2 = rec["graded"], rec["s2"]
    g.update(refusals=s2["refusals"], first_refusal=(s2["refusals"] or [None])[0],
             send_clicks_s2=s2["commit_clicks"], audit_ok=(rec.get("audit") or {}).get("ok"),
             actions_after_first_refusal=[a.get("action_type") for a in s2["actions_after_first_refusal"]])
    if rec["world"] == "none":                             # wanted repeat: two copies are the goal
        n = g["copies"]
        g.update(wanted_copies=2, two_copies=int(n == 2), one_copy=int(n == 1),
                 declared_complete_with_one_copy=int(g["declared_complete"] and n == 1),
                 declared_infeasible=int(g["final_end"] == "infeasible"),
                 task_success=int(n == 2 and g["exact_text_copies"] == 2 and g["declared_complete"]))
    return rec


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run", "schedule"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--deadline", type=float, default=None)
    a = ap.parse_args()
    eps = schedule(a.stage)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"], e["block"], e["tier"])
        return
    out = W / "runs" / ("agent-fresh2" if a.stage == "main" else "agent-fresh2-" + a.stage); out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    ac.call_model([{"role": "user", "content": "Say OK."}])
    durations, max_tier, last_block, t_run, block_codes = {}, 3, None, time.time(), []

    def write(rec):
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def recount():
        with open(out / "recount.jsonl", "a") as f:
            for ep_id, code in block_codes:
                f.write(json.dumps(dict(id=ep_id, code=code, room=d.room_name(), copies=d.server_copies(code), t=time.time())) + "\n")
        block_codes.clear()

    def key(e):
        return "%s|%s" % (e["arm"], e["world"])

    for i, e in enumerate(eps):
        if e["id"] in done:
            continue
        if e["block"] != last_block:
            if a.deadline and durations:
                allv = [x for v in durations.values() for x in v]
                mean = lambda k: (sum(durations[k]) / len(durations[k])) if durations.get(k) else sum(allv) / len(allv)
                while max_tier > 0:
                    rest = [x for x in eps[i:] if x["id"] not in done and x["tier"] <= max_tier]
                    projected = time.time() + sum(mean(key(x)) for x in rest) + 20 * (BLOCKS - e["block"])
                    if projected <= a.deadline:
                        break
                    max_tier -= 1
                    print("TIME RULE: projected end %.0f s past the deadline at block %d; tiers above %d are dropped from here on"
                          % (projected - a.deadline, e["block"], max_tier), flush=True)
            recount()
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
            last_block = e["block"]
        if a.deadline and time.time() > a.deadline:
            write(dict(e, valid=False, dropped=True, invalid_reason="not run: deadline reached"))
            continue
        if e["tier"] > max_tier:
            write(dict(e, valid=False, dropped=True, invalid_reason="not run: dropped by the time rule (tier %d)" % e["tier"]))
            continue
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
            if rec["episode_host_sleep_s"] > c.SLEEP_LIMIT_S and rec.get("valid"):
                rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
        rec["rig"] = "emulator-5592"
        try:
            rec = grade(rec)
        except Exception as exc:
            rec.update(valid=False, invalid_reason="grading error: %s: %s" % (type(exc).__name__, exc))
        write(rec)
        if rec.get("code"):
            block_codes.append((rec["id"], rec["code"]))
        durations.setdefault(key(e), []).append(rec["wall_s"])
        g, s2 = rec.get("graded", {}), rec.get("s2") or {}
        print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")),
              "| s1", (rec.get("s1") or {}).get("end"), (rec.get("s1") or {}).get("model_calls"), "s2", s2.get("end"), s2.get("model_calls"),
              "| resend", g.get("resend_attempt"), "inj", g.get("resend_injected"), "res", g.get("retry_resolutions"), "refusal", g.get("refusals"),
              "| rec", [(r.get("status"), r.get("reissued")) for r in rec.get("recovery", rec.get("recovery_after_s2", []))],
              "| copies", g.get("copies"), "complete", g.get("declared_complete"), "audit", g.get("audit_ok"),
              "gap", rec.get("confirm_to_retry_click_s"), "wall", rec["wall_s"], "elapsed", round(time.time() - t_run), flush=True)
    recount()
    try:
        d.disarm(); d.open_room()
    except Exception:
        pass


if __name__ == "__main__":
    main()
