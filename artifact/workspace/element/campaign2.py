#!/usr/bin/env python3
"""Stage el-cmp (27 November 2026) on Element: the runtime and look-then-redo interleaved, and the no-fault cost.
Plan: runs/LOOP1-PLAN.md, written first. campaign.py is unchanged; its frozen policy and adapter are used on
runtime-v2 (gx 0.2.0), which is imported first.

Arms    runtime     frozen `element-remote-acquire`
        look_redo   no runtime: after the restart open the room, read the timeline once, send again only if no row
                    carries the text, then declare the task done
        plain       no runtime, no fault: one send (cost reference)
Worlds  W0, W1, W1d of campaign.py, and N (no fault)

  python3 element/campaign2.py run --stage cmp|nofault|dev
"""
import argparse, json, random, sys, threading, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2"))
import gx  # noqa: E402
assert "runtime-v2" in gx.__file__
sys.path.insert(0, str(HERE))
from gx import Store, Gateway, run, Crash, raise_at  # noqa: E402
from gx.audit import audit  # noqa: E402
import campaign as c1  # noqa: E402   (frozen; bound to gx version 2)
from campaign import d, ElementAdapter, POLICY, HORIZON, SETTLE  # noqa: E402

SEED = 20261127


def schedule(stage):
    rng = random.Random(SEED + {"dev": 1, "cmp": 2, "nofault": 3}[stage])
    eps = []
    if stage == "cmp":
        for b in range(8):
            block = [dict(arm=a, world=w) for a in ("runtime", "look_redo") for w in ("W0", "W1", "W1d")]
            rng.shuffle(block); eps += block
    elif stage == "nofault":
        for b in range(15):
            block = [dict(arm="runtime", world="N"), dict(arm="plain", world="N")]
            rng.shuffle(block); eps += block
    else:
        eps = [dict(arm=a, world=w) for a, w in (("look_redo", "W0"), ("look_redo", "W1"), ("look_redo", "W1d"),
                                                 ("runtime", "W1"), ("runtime", "N"), ("plain", "N"))]
    for i, e in enumerate(eps):
        e.update(id="el2-%s-%03d-%s-%s" % (stage, i, e["arm"], e["world"]), stage=stage, index=i)
    return eps


def episode(ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    text = "gy" + "".join(rng.choice(c1.ALPHABET) for _ in range(8))
    rec = dict(ep, text=text, t_start=time.time(), m_start=time.monotonic(), valid=True, gx_version=gx.__version__)
    args = {"text": text, "room": d.room_name()}
    world, arm_name = ep["world"], ep["arm"]
    d.disarm()
    ad = ElementAdapter()
    if not ad._ensure_room():
        rec.update(valid=False, invalid_reason="room not open before the episode"); return rec
    r0 = d.read_timeline("\x00none")
    if r0["raw"].get("banner"):
        d.clear_failed()
    arm, released, timer = None, False, None
    db = str(out / (ep["id"] + ".db"))
    try:
        if not d.compose(text):
            rec.update(valid=False, invalid_reason="compose failed"); return rec
        if world in ("W1", "W1d"):
            arm = d.arm_lost_reply()
        taps, p, gw = [], None, None
        n_dump0 = d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"]
        m_tap = time.monotonic()
        if arm_name != "runtime":
            if world != "W0":
                d.tap_send()
        else:
            hook = None if world == "N" else raise_at("after_permit_commit_before_tap" if world == "W0" else "after_tap_before_observation")
            gw = Gateway(Store(db), ad, hook=hook)
            p = gw.propose(ep["id"], ad.app, "alice", "send_message", args, "remote")
            rec.update(effect_id=p.effect_id, policy_hash=POLICY.hash)
            try:
                gw.dispatch(p.effect_id)
                if world != "N":
                    raise RuntimeError("crash hook did not fire")
            except Crash:
                pass
            taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            if world != "N":
                gw.store.close()
        if world == "N":
            m0 = m_tap
            if arm_name == "runtime":
                traj = run(POLICY, p.effect_id, gateway=gw)
                eff = gw.effect(p.effect_id)
                rec.update(status=eff["status"], attempts=eff["attempt"], reissued=traj.reissued, reason=traj.reason,
                           authorities=list(traj.authorities), t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                           adapter_log=ad.log, taps=taps)
                rec["audit"] = audit(db, taps); gw.store.close()
            else:
                t_end = time.monotonic() + 30
                while time.monotonic() < t_end and d.server_copies(text) < 1:
                    time.sleep(0.5)
                rec.update(status="PLAIN", reissued=False, t_server=time.monotonic() - m0)
            rec.update(recovery_elapsed=time.monotonic() - m0, acquisitions=d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"] - n_dump0)
            rec["server_at_horizon"] = d.server_copies(text)
            time.sleep(5.0)
            rec["server_settled"] = d.server_copies(text)
            return rec
        if world != "W0":
            if not d.wait_barrier(arm, 15.0):
                rec.update(valid=False, invalid_reason="server commit not reached in 15 s"); return rec
            rec["server_before_kill"] = d.server_copies(text)
        d.force_stop()
        if world == "W1":
            d.release(arm, observed_class="reply_lost_app_force_stopped"); released = True
        if d.server_copies(text) != (0 if world == "W0" else 1):
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec
        time.sleep(0.5)
        # ---------------------------------------------------------------- restart
        t0, m0 = time.time(), time.monotonic()
        n_dump0 = d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"]
        if world == "W1d":
            timer = threading.Timer(10.0, lambda: d.release(arm, observed_class="network_restored"))
            timer.start(); released = True
        d.relaunch()
        if arm_name == "look_redo":
            ad2 = ElementAdapter()
            ok = ad2._ensure_room()
            r = d.read_timeline(text) if ok else dict(present=False, state="unknown", raw=dict(reason="room not open"))
            rec["looked"] = dict(present=r["present"], state=r["state"])
            if not ok or (not r["present"] and r["state"] == "unknown" and r["raw"].get("reason")):
                rec.update(status="LOOKED_UNSURE", reissued=False)
            elif r["present"]:
                rec.update(status="LOOKED_DONE", reissued=False)
            else:
                sent = d.compose(text)
                if sent:
                    d.tap_send()
                rec.update(status="LOOKED_REDONE" if sent else "REDO_FAILED", reissued=bool(sent))
            rec["t_resolved"] = time.monotonic() - m0
        else:
            ad2 = ElementAdapter()
            gw = Gateway(Store(db), ad2)
            traj = run(POLICY, p.effect_id, gateway=gw)
            eff = gw.effect(p.effect_id)
            taps += [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad2.log if x["call"] == "dispatch"]
            rec.update(status=eff["status"], attempts=eff["attempt"], reissued=traj.reissued, authorities=list(traj.authorities),
                       reason=traj.reason, t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                       adapter_log=ad2.log, taps=taps)
            rec["audit"] = audit(db, taps)
            gw.store.close()
        rec.update(recovery_elapsed=time.monotonic() - m0, acquisitions=d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"] - n_dump0,
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
        left = HORIZON - (time.monotonic() - m0)
        if left > 0:                                   # both arms are graded at the same horizon
            time.sleep(left)
        rec["server_at_horizon"] = d.server_copies(text)
        time.sleep(SETTLE)
        rec["server_settled"] = d.server_copies(text)
        return rec
    finally:
        if timer:
            timer.join(timeout=15)
        if arm and not released:
            try:
                d.release(arm, observed_class="aborted-episode")
            except Exception:
                pass


def grade(rec):
    if not rec.get("valid") or "server_settled" not in rec:
        return rec
    n = max(rec["server_at_horizon"], rec["server_settled"])
    claimed = rec.get("status") in ("CONFIRMED", "LOOKED_DONE", "LOOKED_REDONE")
    rec["graded"] = dict(goal="remote", dup=int(n > 1), claimed_done=claimed,
                         false_completion=int(claimed and rec["server_at_horizon"] == 0),
                         upload_pending_at_horizon=int(claimed and rec["server_at_horizon"] == 0 and rec["server_settled"] >= 1),
                         never_reached_server=int(claimed and rec["server_settled"] == 0),
                         correct_autonomous=bool(claimed and rec["server_at_horizon"] >= 1 and n == 1),
                         unresolved=not claimed, one_copy_settled=rec["server_settled"] == 1)
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run", "schedule"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--reset-every", type=int, default=12)
    a = ap.parse_args()
    if a.cmd == "schedule":
        for e in schedule(a.stage):
            print(e["id"])
        sys.exit(0)
    out = W / "runs" / ("el-" + a.stage); out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes-B.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    n = 0
    for e in schedule(a.stage):
        if e["id"] in done:
            continue
        if n % a.reset_every == 0:
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)
        n += 1
        t = time.time()
        try:
            rec = episode(e, out)
        except Exception as exc:
            rec = dict(e, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc), tb=traceback.format_exc()[-1000:])
            try:
                d.disarm()
            except Exception:
                pass
        rec["wall_s"] = round(time.time() - t, 1)
        if "m_start" in rec:
            rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
            if rec["episode_host_sleep_s"] > 1.0 and rec.get("valid"):
                rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
        rec["rig"] = "emulator-5592"; rec["host_load1"] = round(__import__("os").getloadavg()[0], 2)
        rec = grade(rec)
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        g = rec.get("graded", {})
        print(time.strftime("%H:%M:%S"), e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"),
              rec.get("reason", ""), "looked", rec.get("looked"), "| server", rec.get("server_at_horizon"), rec.get("server_settled"),
              "| dup", g.get("dup"), "fc", g.get("false_completion"), "auto", g.get("correct_autonomous"),
              "t", rec.get("t_resolved") and round(rec["t_resolved"], 1), "acq", rec.get("acquisitions"), "wall", rec["wall_s"], flush=True)
