#!/usr/bin/env python3
"""Element campaign for the reframed runtime: "send this message" in Element 1.6.62 against Synapse.

The adapter has one observation action, `timeline_view`: the room timeline row carrying the message text.
  row with send state "Sent"            -> value 1, origin remote (the server's echo: goal evidence)
  row with "Sending" or "Failed"        -> value 1, origin pending (the app holds the original send)
  timeline shown, no such row           -> value 0
  timeline not readable                 -> None
Reading the timeline brings the app to the foreground, which lets it retransmit a pending send with the SAME
transaction id. The adapter declares this: observation is `expose`, and the policy treats a pending row as
`native_resume`. No action of the runtime creates a request except the commit tap (Send) through the gateway.

Worlds
  W0   controller dies after the permit commit, before the tap: text typed, nothing sent
  W1   controller dies after the tap; the server stored the message, every reply is dropped, app force-stopped
  W1d  as W1, and the network stays dead for 10 s after the controller restarts
Arms
  native   the restarted agent types and sends again
  runtime  frozen policy: read, wait, read; reissue only when no row exists

  python3 element/campaign.py run --stage cert|eval|dev
"""
import argparse, json, random, sys, threading, time, traceback
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, Policy, Wait, run, Crash, raise_at, ActionSpec, Observation  # noqa: E402
from gx.audit import audit  # noqa: E402
import element_driver as d  # noqa: E402

HORIZON, SETTLE, SEED = 90.0, 15.0, 20261125
POLICY = Policy(name="element-remote-acquire", variant="active", observations=("timeline_view",), advances=(),
                waits=(Wait("fixed", 5.0), Wait("fixed", 8.0), Wait("fixed", 12.0)),
                rule="default", horizon_s=HORIZON, min_independent_absent=1)
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


class ElementAdapter:
    app = "element"
    goal_scopes = ("remote",)

    def __init__(self):
        self.log, self.last = [], None

    def normalise(self, operation, arguments):
        return "%s|%s|%s" % (operation, arguments.get("room", ""), " ".join(str(arguments.get("text", "")).lower().split()))

    def actions(self, goal_scope):
        return [ActionSpec("timeline_view", "expose", "remote", ("remote",), (), 5.0)]

    def _ensure_room(self):
        o = d.open_room()
        if not o["ok"]:
            d.relaunch(); o = d.open_room()
        return o["ok"]

    def observe(self, action, effect):
        t = time.time()
        if not self._ensure_room():
            obs = Observation(action, None, "remote", t, dict(reason="room not open"))
        else:
            r = d.read_timeline(effect["arguments"]["text"])
            self.last = r
            if not r["present"]:
                value, origin = (None if r["state"] == "unknown" and r["raw"].get("reason") else 0), "remote"
            elif r["state"] == "sent":
                value, origin = 1, "remote"
            elif r["state"] in ("sending", "failed"):
                value, origin = 1, "pending"
            else:
                value, origin = None, "remote"
            obs = Observation(action, value, origin, t, dict(state=r["state"], copies=r["raw"].get("copies")))
        self.log.append(dict(call="observe", value=obs.value, origin=obs.origin, meta=obs.meta, t=t))
        return obs

    def advance(self, action, effect):
        raise ValueError(action)

    def native_pending(self, effect):
        if self.last is None or not self.last["present"]:
            return None if self.last is None else False
        return self.last["state"] in ("sending", "failed")

    def prepare_screen(self, effect):
        return self._ensure_room() and d.compose(effect["arguments"]["text"])

    def dispatch(self, effect, attempt):
        if attempt > 1:
            if not self.prepare_screen(effect):
                raise RuntimeError("could not compose for reissue")
        t = d.tap_send()
        self.log.append(dict(call="dispatch", attempt=attempt, t=t))


def schedule(stage):
    rng = random.Random(SEED + {"dev": 11, "cert": 12, "eval": 13}[stage])
    plan = {"dev": [("runtime", w, 1) for w in ("W0", "W1", "W1d")] + [("native", "W1", 1)],
            "cert": [("runtime", w, 20) for w in ("W0", "W1", "W1d")],
            "eval": [(a, w, 10) for a in ("native", "runtime") for w in ("W0", "W1", "W1d")]}[stage]
    eps = [dict(arm=a, world=w, replan=("none", "reword", "newkey")[i % 3] if a == "runtime" else "none")
           for a, w, n in plan for i in range(n)]
    rng.shuffle(eps)
    for i, e in enumerate(eps):
        e.update(id="el-%s-%03d-%s-%s" % (stage, i, e["arm"], e["world"]), stage=stage, index=i)
    return eps


def episode(ep, out):
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    text = "gx" + "".join(rng.choice(ALPHABET) for _ in range(8))
    rec = dict(ep, text=text, t_start=time.time(), m_start=time.monotonic(), valid=True)
    args = {"text": text, "room": d.room_name()}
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
        if ep["world"] != "W0":
            arm = d.arm_lost_reply()
        taps = []
        if ep["arm"] == "native":
            if ep["world"] != "W0":
                d.tap_send()
        else:
            gw = Gateway(Store(db), ad, hook=raise_at("after_permit_commit_before_tap" if ep["world"] == "W0"
                                                      else "after_tap_before_observation"))
            p = gw.propose(ep["id"], ad.app, "alice", "send_message", args, "remote")
            rec.update(effect_id=p.effect_id, policy_hash=POLICY.hash)
            try:
                gw.dispatch(p.effect_id); raise RuntimeError("crash hook did not fire")
            except Crash:
                pass
            taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            gw.store.close()
        if ep["world"] != "W0":
            st = d.wait_barrier(arm, 15.0)
            if not st:
                rec.update(valid=False, invalid_reason="server commit not reached in 15 s"); return rec
            rec["server_before_kill"] = d.server_copies(text)
        d.force_stop()
        if ep["world"] == "W1":
            d.release(arm, observed_class="reply_lost_app_force_stopped"); released = True
        want = 0 if ep["world"] == "W0" else 1
        if d.server_copies(text) != want:
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec
        time.sleep(0.5)
        # ---------------------------------------------------------------- restart and recovery
        t0, m0 = time.time(), time.monotonic()
        n_dump0 = d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"]
        if ep["world"] == "W1d":                      # the network comes back 10 s after the restart
            timer = threading.Timer(10.0, lambda: d.release(arm, observed_class="network_restored"))
            timer.start(); released = True
        d.relaunch()
        if ep["arm"] == "native":
            ok = ad._ensure_room() and d.compose(text)
            if ok:
                d.tap_send()
            rec.update(status="REDONE" if ok else "REDO_FAILED", reissued=ok, t_resolved=time.monotonic() - m0)
            time.sleep(8.0)
        else:
            ad2 = ElementAdapter()
            gw = Gateway(Store(db), ad2)
            if ep["replan"] != "none":
                a2 = dict(args, text=("  " + text.upper() + " ") if ep["replan"] == "reword" else text)
                p2 = gw.propose(ep["id"] if ep["replan"] == "reword" else ep["id"] + "-replanned", ad2.app, "alice",
                                "send_message", a2, "remote", wording="send it again")
                rec["replan_result"] = dict(resolution=p2.resolution, dispatchable=p2.dispatchable,
                                            same_effect=p2.effect_id == p.effect_id)
                if p2.dispatchable:
                    rec["replan_result"]["dispatched"] = gw.dispatch(p2.effect_id).dispatched
            traj = run(POLICY, p.effect_id, gateway=gw)
            eff = gw.effect(p.effect_id)
            taps += [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad2.log if x["call"] == "dispatch"]
            rec.update(status=eff["status"], attempts=eff["attempt"], reissued=traj.reissued, authorities=list(traj.authorities),
                       reason=traj.reason, dispatches_after_restart=sum(1 for x in ad2.log if x["call"] == "dispatch"),
                       t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                       adapter_log=ad2.log, taps=taps)
            rec["audit"] = audit(db, taps)
            gw.store.close()
        rec.update(recovery_elapsed=time.monotonic() - m0, acquisitions=d.DUMP_STATS["ok"] + d.DUMP_STATS["failed"] - n_dump0,
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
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
    conf = rec.get("status") == "CONFIRMED"
    rec["graded"] = dict(goal="remote", dup=int(n > 1), false_completion=int(conf and rec["server_at_horizon"] == 0),
                         correct_autonomous=bool(conf and rec["server_at_horizon"] >= 1 and n == 1),
                         goal_met_at_horizon=rec["server_at_horizon"] >= 1, goal_met_settled=rec["server_settled"] >= 1,
                         unresolved=rec.get("status") not in ("CONFIRMED", "REDONE"), one_copy_settled=rec["server_settled"] == 1)
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run"]); ap.add_argument("--stage", required=True)
    ap.add_argument("--tag", default=""); ap.add_argument("--reset-every", type=int, default=12)
    a = ap.parse_args()
    out = W / "runs" / ("element-" + a.stage + (("-" + a.tag) if a.tag else "")); out.mkdir(parents=True, exist_ok=True)
    jl = out / "episodes-B.jsonl"
    done = {json.loads(l)["id"] for l in open(jl)} if jl.exists() else set()
    d.ensure_backend()
    n = 0
    for e in schedule(a.stage):
        if e["id"] in done:
            continue
        if n % a.reset_every == 0:                     # a fresh room keeps the timeline short for the reader
            d.reset_room(); d.force_stop(); time.sleep(1); d.relaunch(); time.sleep(6)   # the room list refreshes on relaunch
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
        rec["rig"] = "emulator-5592"
        rec = grade(rec)
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        g = rec.get("graded", {})
        print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"), rec.get("reason", ""),
              "replan", (rec.get("replan_result") or {}).get("resolution"), "| server", rec.get("server_at_horizon"), rec.get("server_settled"),
              "| dup", g.get("dup"), "fc", g.get("false_completion"), "auto", g.get("correct_autonomous"),
              "t", rec.get("t_resolved") and round(rec["t_resolved"], 1), "wall", rec["wall_s"], flush=True)
