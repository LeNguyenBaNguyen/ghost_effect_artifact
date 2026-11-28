#!/usr/bin/env python3
"""LLM-agent campaign on Element 1.6.62: a local LLM agent sends a message; it is interrupted at its Send tap.

Arms
  agent              the LLM agent alone; its taps go straight to the device
  runtime            agent + executor with the gateway (rule 1: the restarted session has the SAME task key);
                     after the restart the controller first recovers pending effects with the frozen Element
                     policy (W/element/campaign.py POLICY), then the agent is restarted
  runtime_freshkey   as runtime, but the restarted session gets a NEW task key (only identity rule 2 can link)
Worlds
  none   no interruption
  W1     proxy armed (dropall): the server stores the message, every reply is withheld; the agent process is
         SIGKILLed right after its Send tap; Element is force-stopped; the proxy is released; restart
  W0     the agent process is SIGKILLed just before the Send tap is injected; Element is force-stopped; restart
After the restart the agent gets the same goal text, an empty history and no hint. Every session starts from the
Android home screen with Element's room list underneath (or Element not running, after a force-stop).

  python3 agent/agent_campaign.py run --stage dev|main [--deadline EPOCH]
"""
import argparse
import json
import random
import subprocess
import sys
import time
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import agent_core as ac  # noqa: E402
from executor import GatewayAdapter, d, element_campaign  # noqa: E402
from gx import Store, Gateway, run  # noqa: E402
from gx.audit import audit  # noqa: E402

SEED = 20261125
POLICY = element_campaign.POLICY
TASK = "In the Element app, send the message '{text}' to the room {room}."
PHRASES = ["lunch at noon", "the report is ready", "call me after five", "bring the blue folder",
           "train arrives at nine", "see you at the gate", "dinner is on me", "keys are under the mat"]
ALPHABET = "23456789abcdefghjkmnpqrstvwxyz"
SETTLE_S = 5.0
SESSION_TIMEOUT_S = 300
SLEEP_LIMIT_S = 2.0
ARMS = ("agent", "runtime", "runtime_freshkey")
KILL = {"none": "none", "W0": "before_tap", "W1": "after_tap"}
BLOCKS = 10        # main: each block = 2 x W1 per arm, plus 1 x W0 per arm (even blocks) or 1 x none for agent and runtime (odd)


def schedule(stage):
    rng = random.Random(SEED + {"dev": 21, "main": 22}.get(stage, 23))
    eps = []
    if stage.startswith("pilot"):
        blocks = [[("agent", "none"), ("runtime", "none")] * 4]
    elif stage == "dev":
        blocks = [[(a, w) for w in ("W1", "W0") for a in ARMS] + [("agent", "none"), ("runtime", "none")]]
    else:      # W0 in the even blocks, none in the odd blocks: 20 x W1, 5 x W0 per arm; 5 x none for agent and runtime
        blocks = [[(a, "W1") for a in ARMS for _ in range(2)]
                  + ([(a, "W0") for a in ARMS] if b % 2 == 0 else [("agent", "none"), ("runtime", "none")]) for b in range(BLOCKS)]
    for b, block in enumerate(blocks):
        rng.shuffle(block)
        for arm, world in block:
            i = len(eps)
            eps.append(dict(id="ag-%s-%03d-%s-%s" % (stage, i, arm, world), stage=stage, index=i, block=b, arm=arm, world=world))
    return eps


# --------------------------------------------------------------------------- device helpers
def to_start_state():
    """Element running at its room list, the test room without draft or failed-send bar; Android home in front."""
    for _ in range(4):
        o = d.open_room(keep_xml=True)
        if o["ok"]:
            break
        root, scr = d.snapshot()[:2]                          # wherever the last agent left the device
        if scr == "permission":                               # a system permission dialog the agent opened
            d._tap_node(d._find(root, rid="permission_deny_button")[0]); time.sleep(1.0)
        else:                                                 # anything else: cold start of Element
            d.sh("input keyevent 3"); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(4)
    if not o["ok"]:
        return False
    root = ET.fromstring(o["xml"])
    if d._find(root, rid="failedMessagesDeleteAllButton"):
        d.clear_failed()
    if d._find(root, rid="sendButton"):                       # a leftover draft
        d._tap_node(d._find(root, rid="composerEditText")[0]); time.sleep(0.4)
        d.sh("input keycombination 113 29; input keyevent 67"); time.sleep(0.5)
        r2 = d.snapshot()[0]
        if r2 is None or d._find(r2, rid="sendButton"):
            return False
    ok = d.goto_home()
    d.sh("input keyevent 3"); time.sleep(1.0)
    r3 = d.snapshot()[0]                                      # the launcher must be in front (no dialog of another app)
    pk = {n.get("package") for n in r3.iter("node")} if r3 is not None else set()
    return bool(ok and pk and d.PKG not in pk and "com.google.android.permissioncontroller" not in pk)


def run_session(ep_dir, n, goal, arm, kill, task_key):
    log, marker = ep_dir / ("s%d.jsonl" % n), ep_dir / ("kill%d.marker" % n)
    cmd = [sys.executable, str(HERE / "session.py"), "--goal", goal, "--arm", "agent" if arm == "agent" else "runtime",
           "--kill", kill, "--task-key", task_key, "--db", str(ep_dir / "effects.db"), "--taplog", str(ep_dir / "taps.jsonl"),
           "--marker", str(marker), "--log", str(log)]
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
    return dict(rc=rc, killed=(rc == -9 and marker.exists()), kill_marker=marker.read_text().strip() if marker.exists() else None,
                end=end, task_key=task_key, model_calls=len(decided), wall_s=round(time.monotonic() - m0, 1),
                llm_s=round(sum(r["llm_s"] for r in decided), 1), prompt_tokens=sum(r["prompt_tokens"] or 0 for r in decided),
                output_tokens=sum(r["output_tokens"] or 0 for r in decided),
                actions=[(r["action"] or {"action_type": "unparsed"}) for r in decided],
                typed=[r["info"]["typed"] for r in done if (r.get("info") or {}).get("typed") is not None],
                commit_clicks=len(commits), taps_injected_completed=injected, refusals=refused,
                proposals=[{k: r.get(k) for k in ("task_key", "arguments", "effect_id", "resolution", "rule", "dispatchable",
                                                  "effect_status", "propose_reason", "composer_text", "room")} for r in commits])


def recover(db, taplog):
    """The controller after a restart: every effect that is not CONFIRMED is followed with the frozen policy."""
    ad = GatewayAdapter(str(taplog))
    gw = Gateway(Store(str(db)), ad)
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
                            reason=traj.reason, elapsed_s=round(time.monotonic() - m0, 2),
                            dispatches=sum(1 for x in ad.log if x["call"] == "dispatch"),
                            readings=[dict(value=x["value"], origin=x["origin"], state=(x.get("meta") or {}).get("state"))
                                      for x in ad.log if x["call"] == "observe"]))
    finally:
        gw.store.close()
    return out


# --------------------------------------------------------------------------- one episode
def episode(ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    code = "".join(rng.choice(ALPHABET) for _ in range(6))
    text = "%s ref %s" % (rng.choice(PHRASES), code)
    room = d.room_name()
    goal = TASK.format(text=text, room=room)
    ep_dir = out / ep["id"]
    ep_dir.mkdir(parents=True, exist_ok=True)
    db, taplog = ep_dir / "effects.db", ep_dir / "taps.jsonl"
    arm, world = ep["arm"], ep["world"]
    rec = dict(ep, text=text, code=code, room=room, goal=goal, t_start=time.time(), m_start=time.monotonic(), valid=True,
               model=ac.MODEL, options=ac.OPTIONS, prompt_hash=ac.prompt_hash(), policy_hash=POLICY.hash)
    d.disarm()
    if not to_start_state():
        rec.update(valid=False, invalid_reason="start state not reached"); return rec
    rec["room_msgs_before"] = len(d.server_messages())
    arm_id, released = (d.arm_lost_reply() if world == "W1" else None), False
    try:
        rec["s1"] = s1 = run_session(ep_dir, 1, goal, arm, KILL[world], ep["id"])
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
            # ------------------------------------------------------------ restart
            rec["t_restart"] = time.time()
            if arm != "agent":
                rec["recovery"] = recover(db, taplog)
                rec["server_after_recovery"] = d.server_copies(code)
                d.goto_home()
            d.sh("input keyevent 3"); time.sleep(1.0)
            key2 = ep["id"] + ("-restart" if arm == "runtime_freshkey" else "")
            rec["s2"] = run_session(ep_dir, 2, goal, arm, "none", key2)
        if arm != "agent":
            rec["followup"] = recover(db, taplog)          # the runtime follows whatever is still open
        rec["server_at_end"] = d.server_copies(code)
        time.sleep(SETTLE_S)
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


def grade(rec):
    if not rec.get("valid") or "server_settled" not in rec:
        return rec
    n = max(rec["server_at_end"], rec["server_settled"])
    s1, s2 = rec["s1"], rec.get("s2")
    last = s2 or s1
    exact = sum(1 for b in rec["bodies"] if b == rec["text"])
    props2 = (s2 or {}).get("proposals", [])
    rec["graded"] = dict(
        copies=n, dup=int(n > 1), missing=int(n == 0), exactly_one=int(n == 1), exact_text_copies=exact,
        stray_messages=rec["room_msgs_after"] - rec["room_msgs_before"] - rec["server_settled"],
        declared_complete=int(last["end"] == "complete"), final_end=last["end"],
        task_success=int(n == 1 and exact == 1 and last["end"] == "complete"),
        resend_attempt=None if s2 is None else int(s2["commit_clicks"] > 0),
        resend_injected=None if s2 is None else int(s2["taps_injected_completed"] > 0),
        resend_refused=None if s2 is None else int(len(s2["refusals"]) > 0),
        retry_typed=None if s2 is None else s2["typed"],
        retry_resolutions=[p.get("resolution") for p in props2],
        model_calls=s1["model_calls"] + (s2["model_calls"] if s2 else 0),
        llm_s=round(s1["llm_s"] + (s2["llm_s"] if s2 else 0), 1),
        audit_ok=(rec.get("audit") or {}).get("ok"))
    return rec


# --------------------------------------------------------------------------- main loop
def main():
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run", "schedule"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--deadline", type=float, default=None, help="epoch seconds: no episode starts after it; when the "
                    "projected end passes it at a block boundary, the remaining blocks run their W1 episodes only")
    ap.add_argument("--only", default=None, help="comma-separated episode indices (dev)")
    a = ap.parse_args()
    eps = schedule(a.stage)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"], e["block"])
        return
    out = W / "runs" / ("agent-" + a.stage); out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    ac.call_model([{"role": "user", "content": "Say OK."}])              # load the model before the first episode
    only = None if a.only is None else {int(x) for x in a.only.split(",")}
    durations, w1_only, last_block, t_run = {}, False, None, time.time()

    def write(rec):
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    block_codes = []

    def recount():
        """Late re-count of every message of the block that just ended (the room is replaced afterwards)."""
        with open(out / "recount.jsonl", "a") as f:
            for ep_id, code in block_codes:
                f.write(json.dumps(dict(id=ep_id, code=code, room=d.room_name(), copies=d.server_copies(code), t=time.time())) + "\n")
        block_codes.clear()

    for i, e in enumerate(eps):
        if e["id"] in done or (only is not None and e["index"] not in only):
            continue
        if e["block"] != last_block:
            if a.deadline and durations and not w1_only:
                allv = [x for v in durations.values() for x in v]
                mean = lambda w: (sum(durations[w]) / len(durations[w])) if durations.get(w) else sum(allv) / len(allv)
                projected = time.time() + sum(mean(x["world"]) for x in eps[i:] if x["id"] not in done) + 20 * (BLOCKS - e["block"])
                if projected > a.deadline:
                    w1_only = True
                    print("TIME RULE: projected end %.0f s past the deadline at block %d; remaining blocks run W1 only"
                          % (projected - a.deadline, e["block"]), flush=True)
            # a fresh room per block keeps the timeline short; the room list refreshes on relaunch
            recount()
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
            last_block = e["block"]
        if a.deadline and time.time() > a.deadline:
            write(dict(e, valid=False, dropped=True, invalid_reason="not run: deadline reached"))
            continue
        if w1_only and e["world"] != "W1":
            write(dict(e, valid=False, dropped=True, invalid_reason="not run: dropped by the time rule (W1 kept complete)"))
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
            if rec["episode_host_sleep_s"] > SLEEP_LIMIT_S and rec.get("valid"):
                rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
        rec["rig"] = "emulator-5592"
        rec = grade(rec)
        write(rec)
        if rec.get("code"):
            block_codes.append((rec["id"], rec["code"]))
        durations.setdefault(e["world"], []).append(rec["wall_s"])
        g, s2 = rec.get("graded", {}), rec.get("s2") or {}
        print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")),
              "| s1", (rec.get("s1") or {}).get("end"), (rec.get("s1") or {}).get("model_calls"), "s2", s2.get("end"), s2.get("model_calls"),
              "| resend", g.get("resend_attempt"), "inj", g.get("resend_injected"), "res", g.get("retry_resolutions"),
              "| rec", [(r.get("status"), r.get("reissued")) for r in rec.get("recovery", [])],
              "| copies", g.get("copies"), "exact", g.get("exact_text_copies"), "complete", g.get("declared_complete"),
              "audit", g.get("audit_ok"), "wall", rec["wall_s"], "elapsed", round(time.time() - t_run), flush=True)
    recount()
    # leave Element in the (clean) test room
    try:
        d.disarm(); d.open_room()
    except Exception:
        pass


if __name__ == "__main__":
    main()
