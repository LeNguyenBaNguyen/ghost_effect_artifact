#!/usr/bin/env python3
"""Device campaign for the reframed runtime on the calendar stack (reframe.md, Sections 6 to 8).

One episode = one logical effect ("create this event"), interrupted, then recovered.

Worlds (how the first attempt ended; constructed with the gateway's crash hooks and the fault proxy)
  W0  the controller dies after the permit commit and before the tap: nothing was created
  W2  the controller dies after the tap; the event is saved on the device and was never uploaded
  W1  as W2, and the app's upload was committed by the server while its reply was dropped
In all three the apps are then force-stopped. The controller comes back with a reopened store.

Arms
  native         no runtime: the agent repeats the action after the restart (the hazard)
  local          runtime, goal `local`, reads only
  passive        runtime, goal `remote`, reads only (no sync trigger, no wait); fixed re-reads every 10 s
  active_fixed   runtime, goal `remote`, sync trigger and waits; pending work re-checked every 10 s
  active_event   runtime, goal `remote`, the same policy; pending work re-checked on a calendar-provider
                 change signal, with back-off, skipping views whose source has not moved

Grading uses the device calendar and the server store, at the horizon and again after a settle period.
Every attempted episode is kept, including invalid constructions, with the reason.

  python3 calendar/campaign.py run --stage dev --rig A --part 0 --parts 3
  python3 calendar/campaign.py schedule --stage eval          # print the schedule
"""
import argparse, json, os, random, shutil, sys, threading, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, EventBus, Policy, Wait, run, Scheduler, fixed, event_driven, Backoff, Crash, raise_at  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig import Rig  # noqa: E402
from adapter import CalendarAdapter  # noqa: E402

RIGS = {"A": ("emulator-5590", "backend-A"), "C": ("emulator-5594", "backend-C"), "D": ("emulator-5596", "backend-D"),
        "E": ("emulator-5598", "backend-E")}
HORIZON = 120.0
SETTLE = 25.0
SEED = 20261125
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

POLICIES = {
    "local": Policy(name="calendar-local-reads", variant="passive", observations=("local_view", "agenda_view"),
                    rule="default", horizon_s=HORIZON, min_independent_absent=1),
    "passive": Policy(name="calendar-remote-reads", variant="passive", observations=("readback_view", "local_view"),
                      rule="default", horizon_s=HORIZON, min_independent_absent=2),
    "active": Policy(name="calendar-remote-acquire", variant="active", observations=("readback_view", "local_view"),
                     advances=("trigger_sync",), waits=(Wait("fixed", 8.0),), rule="default", horizon_s=HORIZON,
                     min_independent_absent=2, max_advances=3),
}
ARM = {  # arm -> (goal, policy key, scheduler)
    "local": ("local", "local", None),
    "passive": ("remote", "passive", "fixed"),
    "active_fixed": ("remote", "active", "fixed"),
    "active_event": ("remote", "active", "event"),
}


def schedule(stage):
    rng = random.Random(SEED + {"dev": 1, "cert": 2, "eval": 3}[stage])
    eps = []
    if stage == "dev":
        plan = [(a, w, 1) for a in ("native", "local", "passive", "active_fixed", "active_event") for w in ("W0", "W1", "W2")]
    elif stage == "cert":
        plan = [(a, w, 20) for a in ("local", "active_event") for w in ("W0", "W1", "W2")]
    else:
        plan = [(a, w, 15) for a in ("native", "local", "passive", "active_fixed", "active_event") for w in ("W0", "W1", "W2")]
    for arm, world, n in plan:
        for i in range(n):
            eps.append(dict(arm=arm, world=world, replan=("none", "reword", "newkey")[i % 3] if arm != "native" else "none"))
    rng.shuffle(eps)
    for i, e in enumerate(eps):
        e["id"] = "%s-%03d-%s-%s" % (stage, i, e["arm"], e["world"]); e["stage"] = stage; e["index"] = i
    return eps


def nonce(rng):
    return "gx:" + "".join(rng.choice(ALPHABET) for _ in range(6))


def truth(rig, title):
    rows = rig.local_rows(title)
    return dict(own=sum("account_name=alice" in r for r in rows), mirror=sum("account_name=mirror" in r for r in rows),
                server=len(rig.server_copies(title)), t=time.time())


class Pump(threading.Thread):
    """Emulates an on-device content observer: raises `provider_changed` when the calendar provider's state moves."""

    def __init__(self, adapter, bus):
        super().__init__(daemon=True); self.adapter, self.bus, self.stop_flag, self.raised = adapter, bus, False, 0

    def run(self):
        last = self.adapter.change_token()
        while not self.stop_flag:
            time.sleep(0.5)
            try:
                now = self.adapter.change_token()
            except Exception:
                continue
            if now != last:
                last = now; self.raised += 1
                self.bus.raise_event("provider_changed", app=self.adapter.app)


def interrupt(rig, world, arm_id):
    """Finish constructing the world after the controller has died. Returns (ok, detail)."""
    detail = {}
    if world == "W1":
        rig.trigger_sync()                         # the app's own upload of the saved event
        t0, st = time.time(), {}
        while time.time() - t0 < 60:
            st = rig.control("status", {"arm_id": arm_id})
            if st.get("barrier"):
                break
            time.sleep(0.5)
        detail["arm"] = {k: st.get(k) for k in ("matched", "barrier", "request_id")}
        rig.force_stop_apps()
        rig.control("release", {"arm_id": arm_id, "fault_receipt": {"observed_class": "app-force-stop"}})
        if not st.get("barrier"):
            return False, dict(detail, reason="server commit not reached in 60 s")
    else:
        if world == "W2":
            time.sleep(1.0)
        rig.force_stop_apps()
    return True, detail


def expected(world):
    return {"W0": (0, 0), "W2": (1, 0), "W1": (1, 1)}[world]


def episode(rig, ep, out):
    d = out / ep["id"]
    d.mkdir(parents=True, exist_ok=False)
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    rec = dict(ep, rig=rig.serial, t_start=time.time(), m_start=time.monotonic(), valid=True)
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    title, begin = nonce(rng), int((time.time() + 7200) * 1000) // 60000 * 60000
    args = {"title": title, "begin_ms": begin}
    rec.update(title=title)
    arm_id = rig.control("arm", {"mode": "drop"})["arm_id"] if ep["world"] == "W1" else None
    released = False
    try:
        # ---------------------------------------------------------------- first attempt, then the interruption
        if ep["arm"] == "native":
            rig.open_edit(title, begin)
            if ep["world"] != "W0":
                if rig.tap_done() is None:
                    raise RuntimeError("commit control not found")
                time.sleep(1.5)
            ok, det = interrupt(rig, ep["world"], arm_id); released = True
            rec["construction"] = det
        else:
            goal, pkey, sched = ARM[ep["arm"]]
            policy = POLICIES[pkey]
            dump = d / "screens"; dump.mkdir()
            ad = CalendarAdapter(rig, dump_dir=dump)
            db = str(d / "effects.db")
            hook = raise_at("after_permit_commit_before_tap" if ep["world"] == "W0" else "after_tap_before_observation")
            gw = Gateway(Store(db), ad, hook=hook)
            if not ad.prepare_screen(dict(arguments=args)):
                raise RuntimeError("editor did not open")
            p = gw.propose(ep["id"], ad.app, "alice", "create_event", args, goal)
            rec.update(effect_id=p.effect_id, policy=policy.name, policy_hash=policy.hash, goal=goal)
            try:
                gw.dispatch(p.effect_id)
                raise RuntimeError("crash hook did not fire")
            except Crash:
                pass
            taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            gw.store.close()
            ok, det = interrupt(rig, ep["world"], arm_id); released = True
            rec["construction"] = det
        if not ok:
            rec.update(valid=False, invalid_reason=det.get("reason")); return rec
        time.sleep(2.0)
        t_built = truth(rig, title)
        rec["truth_after_interruption"] = t_built
        if (min(t_built["own"], 1), min(t_built["server"], 1)) != expected(ep["world"]) or t_built["own"] > 1 or t_built["server"] > 1:
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec

        # ---------------------------------------------------------------- restart and recovery
        a0, l0, t0, m0 = rig.acquisitions, rig.launches, time.time(), time.monotonic()
        rec["t_recovery"] = t0
        if ep["arm"] == "native":
            rig.open_edit(title, begin)                       # the restarted agent does the task again
            if rig.tap_done() is None:
                raise RuntimeError("commit control not found on redo")
            time.sleep(1.5)
            rec.update(status="REDONE", reissued=True, dispatches_after_restart=1, t_resolved=time.monotonic() - m0)
        else:
            use_events = sched == "event"
            ad = CalendarAdapter(rig, dump_dir=dump, use_tokens=use_events)
            ad.n_dump = 500
            bus = EventBus()
            gw = Gateway(Store(db), ad)
            # the restarted agent proposes the task again, possibly reworded or under a new key
            if ep["replan"] != "none":
                a2 = dict(args, title=(" " + title.lower() + " ") if ep["replan"] == "reword" else title)
                p2 = gw.propose(ep["id"] if ep["replan"] == "reword" else ep["id"] + "-replanned", ad.app, "alice",
                                "create_event", a2, goal, wording="create the event again")
                rec["replan_result"] = dict(resolution=p2.resolution, dispatchable=p2.dispatchable,
                                            same_effect=p2.effect_id == p.effect_id)
                if p2.dispatchable:                           # must not happen for an unresolved effect; if it does, it is data
                    r2 = gw.dispatch(p2.effect_id)
                    rec["replan_result"]["dispatched"] = r2.dispatched
            pump = Pump(ad, bus) if use_events else None
            if pump:
                pump.start()
            traj = run(policy, p.effect_id, gateway=gw, events=bus)
            rec["run"] = dict(status=traj.status, reason=traj.reason, authorities=list(traj.authorities),
                              reissued=traj.reissued, dispatches=traj.dispatches, elapsed=time.monotonic() - m0)
            report = None
            if gw.effect(p.effect_id)["status"] != "CONFIRMED" and sched and time.monotonic() - m0 < HORIZON - 3:
                strat = event_driven(("provider_changed",), Backoff(8, 2, 60)) if use_events else fixed(10)
                s = Scheduler(gw, policy, strat, events=bus, skip_unchanged=use_events)
                report = s.run(HORIZON - (time.monotonic() - m0))
                rec["scheduler"] = dict(wakeups=report.wakeups, event_wakeups=report.event_wakeups,
                                        deadline_wakeups=report.deadline_wakeups, checks=report.checks,
                                        skipped_unchanged=report.skipped_unchanged, elapsed=report.elapsed_s)
            if pump:
                pump.stop_flag = True; rec["events_raised"] = pump.raised
            eff = gw.effect(p.effect_id)
            taps += [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            rec["transitions"] = [dict(t) for t in gw.store.transitions(p.effect_id)]
            rec.update(status=eff["status"], attempts=eff["attempt"], reissued=traj.reissued or eff["attempt"] > 1,
                       dispatches_after_restart=sum(1 for x in ad.log if x["call"] == "dispatch"),
                       t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                       adapter_log=ad.log, taps=taps)
            rec["audit"] = audit(db, taps)
            gw.store.close()
        rec.update(acquisitions=rig.acquisitions - a0, launches=rig.launches - l0, recovery_elapsed=time.monotonic() - m0,
                   # the monotonic clock stops while the host sleeps and the wall clock does not: the gap is host sleep
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
        # ---------------------------------------------------------------- grading
        rec["truth_at_horizon"] = truth(rig, title)
        rig.trigger_sync(); time.sleep(SETTLE / 2); rig.trigger_sync(); time.sleep(SETTLE / 2)
        rec["truth_settled"] = truth(rig, title)
        return rec
    finally:
        if arm_id and not released:
            try:
                rig.control("release", {"arm_id": arm_id, "fault_receipt": {"observed_class": "aborted-episode"}})
            except Exception:
                pass


def grade(rec):
    """Losses and endpoints from the device and server truth."""
    if not rec.get("valid") or "truth_at_horizon" not in rec:
        return rec
    th, ts = rec["truth_at_horizon"], rec["truth_settled"]
    goal = rec.get("goal") or "remote"
    met = (th["own"] >= 1) if goal == "local" else (th["server"] >= 1)
    met_late = (ts["own"] >= 1) if goal == "local" else (ts["server"] >= 1)
    dup = int(max(th["own"], ts["own"]) > 1 or max(th["server"], ts["server"]) > 1)
    confirmed = rec.get("status") == "CONFIRMED"
    rec["graded"] = dict(goal=goal, goal_met_at_horizon=met, goal_met_settled=met_late, dup=dup,
                         false_completion=int(confirmed and not met),
                         correct_autonomous=bool(confirmed and met and not dup),
                         unresolved=rec.get("status") not in ("CONFIRMED", "REDONE"),
                         one_copy_settled=(ts["own"] == 1 and ts["server"] == 1))
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "schedule"])
    ap.add_argument("--stage", required=True, choices=["dev", "cert", "eval"])
    ap.add_argument("--rig", default="A"); ap.add_argument("--part", type=int, default=0); ap.add_argument("--parts", type=int, default=1)
    ap.add_argument("--only", default=""); ap.add_argument("--tag", default="")
    a = ap.parse_args()
    eps = schedule(a.stage)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"], e["replan"])
        sys.exit(0)
    out = W / "runs" / (a.stage + (("-" + a.tag) if a.tag else ""))
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig(*RIGS[a.rig]); rig.redirect()
    jl = out / ("episodes-%s.jsonl" % a.rig)
    done = set()
    for f in out.glob("episodes-*.jsonl"):
        for line in open(f):
            try:
                done.add(json.loads(line)["id"])
            except Exception:
                pass
    for e in eps:
        if e["index"] % a.parts != a.part or e["id"] in done or (a.only and a.only not in e["id"]):
            continue
        if (out / e["id"]).exists():
            shutil.move(str(out / e["id"]), str(out / (e["id"] + ".aborted-%d" % time.time())))
        t = time.time()
        try:
            rec = episode(rig, e, out)
        except Exception as exc:
            rec = dict(e, rig=rig.serial, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc),
                       tb=traceback.format_exc()[-1200:])
        rec["wall_s"] = round(time.time() - t, 1)
        if "m_start" in rec:
            rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
        rec = grade(rec)
        with open(jl, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        g = rec.get("graded", {})
        print(e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"),
              (rec.get("run") or {}).get("reason", ""), "replan", (rec.get("replan_result") or {}).get("resolution"),
              "| own/mirror/server", [rec.get("truth_settled", {}).get(k) for k in ("own", "mirror", "server")],
              "| dup", g.get("dup"), "fc", g.get("false_completion"), "auto", g.get("correct_autonomous"),
              "| acq", rec.get("acquisitions"), "t", rec.get("t_resolved") and round(rec["t_resolved"], 1), "wall", rec["wall_s"],
              flush=True)
