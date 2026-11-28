#!/usr/bin/env python3
"""Second device campaign on the calendar stack, added after the 25 November reviews. campaign.py is unchanged and
its three frozen policies are used here with the same hashes.

New fault worlds (W0, W1, W2 are those of campaign.py)
  W3  as W2 (event saved on the device, never uploaded), and the device has no route to the server from before
      the tap until 60 s after the restart: the server can commit only late, after connectivity returns
  W4  as W3 with the cut lasting until 180 s after the restart, beyond the 120 s horizon
  W5  as W2 without a force-stop: the apps are sent to the background and killed (scheduled work survives), and
      the device then sits in forced deep idle (Doze) with the screen off for 45 s before the controller returns
  W6  as W0 (controller dies before the tap, nothing created), with the network cut of W3: the reissue that the
      policy grants has to wait for connectivity
New arms
  look_redo     baseline without a runtime: the restarted agent looks once (searches the calendar for the title)
                and repeats the action only if it sees no such event; then it declares the task done
  ledger_ask    baseline: the durable record alone. The effect is held and the user is asked; nothing is read
  noroute       runtime, goal `remote`, adapter without the read-back route: no declared action bears on the goal
  refresh       runtime, goal `remote`: reads, plus a refresh of the read-back account only (cannot upload)
Stages
  dev2   one episode per new construction (checks the constructions; no policy is tuned on it)
  acq    passive / refresh / active_fixed x W0, W1, W2, horizon 300 s: what acquisition adds, by horizon
  base   the baselines, and redo on the new worlds
  cert2  per-world certification of the two frozen calendar policies on the old and the new worlds

  python3 calendar/campaign2.py run --stage dev2 --rig A --part 0 --parts 4
"""
import argparse, dataclasses, json, random, shutil, sys, threading, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, EventBus, Policy, Wait, run, Scheduler, fixed, event_driven, Backoff, Crash, raise_at  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402
import campaign as c1  # noqa: E402

RIGS, SEED, SETTLE = c1.RIGS, c1.SEED + 100, c1.SETTLE
POL = dict(c1.POLICIES)
POL["refresh"] = Policy(name="calendar-remote-refresh", variant="active", observations=("readback_view", "local_view"),
                        advances=("refresh_readback",), waits=(Wait("fixed", 8.0),), rule="default", horizon_s=c1.HORIZON,
                        min_independent_absent=2, max_advances=3)
POL["noroute"] = Policy(name="calendar-remote-noroute", variant="passive", observations=("local_view", "agenda_view"),
                        rule="default", horizon_s=c1.HORIZON, min_independent_absent=1)
ARM = {  # arm -> (goal, policy key, scheduler, adapter options)
    "local": ("local", "local", None, {}),
    "passive": ("remote", "passive", "fixed", {}),
    "refresh": ("remote", "refresh", "fixed", dict(refresh=True)),
    "active_fixed": ("remote", "active", "fixed", {}),
    "active_event": ("remote", "active", "event", {}),
    "noroute": ("remote", "noroute", None, dict(readback=False)),
}
BASELINES = ("native", "look_redo", "ledger_ask")
CUT_S = {"W3": 60.0, "W4": 180.0, "W6": 60.0}
BEFORE_TAP = ("W0", "W6")
IDLE_S = 45.0
STAGE_HORIZON = {"acq": 300.0}
PLAN = {
    "dev2": [(a, w, 1) for a, w in (("native", "W3"), ("native", "W5"), ("native", "W6"), ("look_redo", "W0"), ("look_redo", "W1"),
                                    ("ledger_ask", "W1"), ("noroute", "W1"), ("refresh", "W0"), ("refresh", "W2"), ("passive", "W2"),
                                    ("active_event", "W3"), ("active_event", "W4"), ("active_event", "W5"), ("active_event", "W6"),
                                    ("local", "W5"), ("active_fixed", "W1"))],
    "acq": [(a, w, 15) for a in ("passive", "refresh", "active_fixed") for w in ("W0", "W1", "W2")],
    "base": [("look_redo", w, 10) for w in ("W0", "W1", "W2", "W3", "W5")] + [("ledger_ask", w, 10) for w in ("W0", "W1", "W2")]
            + [("noroute", w, 10) for w in ("W0", "W1", "W2")] + [("native", w, 10) for w in ("W3", "W5", "W6")],
    "cert2": [("active_event", w, 54) for w in ("W0", "W1", "W2", "W3", "W4", "W5", "W6")]
             + [("local", w, 49) for w in ("W0", "W1", "W2", "W5")],
}


def schedule(stage):
    rng = random.Random(SEED + sorted(PLAN).index(stage))
    eps = []
    for arm, world, n in PLAN[stage]:
        for i in range(n):
            eps.append(dict(arm=arm, world=world, replan=("none", "reword", "newkey")[i % 3] if arm in ARM else "none"))
    rng.shuffle(eps)
    for i, e in enumerate(eps):
        e["id"] = "%s-%03d-%s-%s" % (stage, i, e["arm"], e["world"]); e["stage"] = stage; e["index"] = i
    return eps


class ServerWatch(threading.Thread):
    """Grading only: when did the server first hold the event? Reads the server's store on the host."""

    def __init__(self, rig, title, m0):
        super().__init__(daemon=True); self.rig, self.title, self.m0, self.first, self.stop_flag = rig, title, m0, None, False

    def run(self):
        while not self.stop_flag and self.first is None:
            try:
                if self.rig.server_copies(self.title):
                    self.first = time.monotonic() - self.m0
            except Exception:
                pass
            time.sleep(1.0)


def interrupt(rig, world, arm_id):
    if world == "W1":
        return c1.interrupt(rig, world, arm_id)
    detail = {}
    if world == "W5":
        time.sleep(1.0)
        detail["killed_ns"] = rig.background_kill()
        detail["idle_state"] = rig.force_idle(IDLE_S)
    else:
        if world not in BEFORE_TAP:
            time.sleep(1.0)
        rig.force_stop_apps()
    return True, detail


def world_ok(world, t):
    own, srv = min(t["own"], 1), min(t["server"], 1)
    if t["own"] > 1 or t["server"] > 1:
        return False
    if world in BEFORE_TAP:
        return (own, srv) == (0, 0)
    if world == "W1":
        return (own, srv) == (1, 1)
    if world == "W5":
        return own == 1                  # the upload may or may not have happened before the idle period
    return (own, srv) == (1, 0)


def episode(rig, ep, out, horizon):
    d = out / ep["id"]
    d.mkdir(parents=True, exist_ok=False)
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    rec = dict(ep, rig=rig.serial, t_start=time.time(), m_start=time.monotonic(), valid=True, horizon=horizon)
    world = ep["world"]
    rig.net_cut(False)
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    title, begin = c1.nonce(rng), int((time.time() + 7200) * 1000) // 60000 * 60000
    args = {"title": title, "begin_ms": begin}
    rec.update(title=title)
    arm_id = rig.control("arm", {"mode": "drop"})["arm_id"] if world == "W1" else None
    released, timer, watch = False, None, None
    try:
        if world in CUT_S and not rig.net_cut(True):
            rec.update(valid=False, invalid_reason="network cut not installed"); return rec
        # ---------------------------------------------------------------- first attempt, then the interruption
        runtime_arm = ep["arm"] in ARM or ep["arm"] == "ledger_ask"
        if not runtime_arm:
            rig.open_edit(title, begin)
            if world not in BEFORE_TAP:
                if rig.tap_done() is None:
                    raise RuntimeError("commit control not found")
                time.sleep(1.5)
            ok, det = interrupt(rig, world, arm_id); released = True
        else:
            goal, pkey, sched, opts = ARM.get(ep["arm"], ("remote", "active", None, {}))
            policy = POL[pkey]
            if horizon != policy.horizon_s:
                policy = dataclasses.replace(policy, horizon_s=horizon, name=policy.name + "-h%d" % horizon)
            dump = d / "screens"; dump.mkdir()
            ad = CalendarAdapter2(rig, dump_dir=dump, **opts)
            db = str(d / "effects.db")
            hook = raise_at("after_permit_commit_before_tap" if world in BEFORE_TAP else "after_tap_before_observation")
            gw = Gateway(Store(db), ad, hook=hook)
            if not ad.prepare_screen(dict(arguments=args)):
                raise RuntimeError("editor did not open")
            p = gw.propose(ep["id"], ad.app, "alice", "create_event", args, goal)
            rec.update(effect_id=p.effect_id, goal=goal)
            if ep["arm"] in ARM:
                rec.update(policy=policy.name, policy_hash=policy.hash)
            try:
                gw.dispatch(p.effect_id)
                raise RuntimeError("crash hook did not fire")
            except Crash:
                pass
            taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            gw.store.close()
            ok, det = interrupt(rig, world, arm_id); released = True
        rec["construction"] = det
        if not ok:
            rec.update(valid=False, invalid_reason=det.get("reason")); return rec
        time.sleep(2.0)
        t_built = c1.truth(rig, title)
        rec["truth_after_interruption"] = t_built
        if not world_ok(world, t_built):
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec

        # ---------------------------------------------------------------- restart and recovery
        a0, l0, t0, m0 = rig.acquisitions, rig.launches, time.time(), time.monotonic()
        rec["t_recovery"] = t0
        if world in CUT_S:
            timer = threading.Timer(CUT_S[world], lambda: rig.net_cut(False)); timer.daemon = True; timer.start()
            rec["cut_s"] = CUT_S[world]
        watch = ServerWatch(rig, title, m0); watch.start()
        if ep["arm"] == "native":
            rig.open_edit(title, begin)
            if rig.tap_done() is None:
                raise RuntimeError("commit control not found on redo")
            time.sleep(1.5)
            rec.update(status="REDONE", reissued=True, dispatches_after_restart=1, t_resolved=time.monotonic() - m0)
        elif ep["arm"] == "look_redo":
            seen, rows, xml = rig.read_view("search", title)
            (d / "look.xml").write_text(xml or "", encoding="utf-8")
            rec.update(looked=seen, looked_rows=rows)
            if seen == 1:
                rec.update(status="LOOKED_DONE", reissued=False, dispatches_after_restart=0)
            else:
                rig.open_edit(title, begin)
                if rig.tap_done() is None:
                    raise RuntimeError("commit control not found on redo")
                time.sleep(1.5)
                rec.update(status="LOOKED_REDONE", reissued=True, dispatches_after_restart=1)
            rec["t_resolved"] = time.monotonic() - m0
        elif ep["arm"] == "ledger_ask":
            gw = Gateway(Store(db), CalendarAdapter2(rig))
            open_effects = gw.pending()
            eff = gw.effect(p.effect_id)
            rec.update(status="ASK", effect_status=eff["status"], pending=len(open_effects), reissued=False,
                       dispatches_after_restart=0, t_resolved=None, taps=taps, audit=audit(db, taps))
            gw.store.close()
        else:
            use_events = sched == "event"
            ad = CalendarAdapter2(rig, dump_dir=dump, use_tokens=use_events, **opts)
            ad.n_dump = 500
            bus = EventBus()
            gw = Gateway(Store(db), ad)
            if ep["replan"] != "none":
                a2 = dict(args, title=(" " + title.lower() + " ") if ep["replan"] == "reword" else title)
                p2 = gw.propose(ep["id"] if ep["replan"] == "reword" else ep["id"] + "-replanned", ad.app, "alice",
                                "create_event", a2, goal, wording="create the event again")
                rec["replan_result"] = dict(resolution=p2.resolution, dispatchable=p2.dispatchable,
                                            same_effect=p2.effect_id == p.effect_id)
                if p2.dispatchable:
                    r2 = gw.dispatch(p2.effect_id)
                    rec["replan_result"]["dispatched"] = r2.dispatched
            pump = c1.Pump(ad, bus) if use_events else None
            if pump:
                pump.start()
            traj = run(policy, p.effect_id, gateway=gw, events=bus)
            rec["run"] = dict(status=traj.status, reason=traj.reason, authorities=list(traj.authorities),
                              reissued=traj.reissued, dispatches=traj.dispatches, elapsed=time.monotonic() - m0)
            if gw.effect(p.effect_id)["status"] != "CONFIRMED" and sched and time.monotonic() - m0 < horizon - 3:
                strat = event_driven(("provider_changed",), Backoff(8, 2, 60)) if use_events else fixed(10)
                s = Scheduler(gw, policy, strat, events=bus, skip_unchanged=use_events)
                report = s.run(horizon - (time.monotonic() - m0))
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
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
        # ---------------------------------------------------------------- grading
        # An arm that stopped without a confirmation (baselines, held effects) is graded at the horizon, like the others.
        if rec.get("status") != "CONFIRMED":
            left = horizon - (time.monotonic() - m0)
            if left > 0:
                time.sleep(left)
        rec["truth_at_horizon"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
        if timer is not None:                       # the settling read needs the network back
            timer.join(timeout=max(0.0, CUT_S[world] - (time.monotonic() - m0)) + 5)
            rig.net_cut(False)
        rig.trigger_sync(); time.sleep(SETTLE / 2); rig.trigger_sync(); time.sleep(SETTLE / 2)
        if timer is not None:                       # a connection that was black-holed can keep the app's sync stuck for a while
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 150 and not rig.server_copies(title):
                rig.trigger_sync(); time.sleep(15)
            time.sleep(5)
            rec["settle_extra_s"] = round(time.monotonic() - t_wait, 1)
        rec["truth_settled"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
        rec["t_server_first"] = watch.first
        return rec
    finally:
        if watch is not None:
            watch.stop_flag = True
        if timer is not None:
            timer.cancel()
        try:
            rig.net_cut(False)
        except Exception:
            pass
        if arm_id and not released:
            try:
                rig.control("release", {"arm_id": arm_id, "fault_receipt": {"observed_class": "aborted-episode"}})
            except Exception:
                pass


CLAIMS_DONE = ("REDONE", "LOOKED_DONE", "LOOKED_REDONE")


def grade(rec):
    """As campaign.grade, with the baselines' claim of completion graded like a confirmation."""
    if not rec.get("valid") or "truth_at_horizon" not in rec:
        return rec
    th, ts = rec["truth_at_horizon"], rec["truth_settled"]
    goal = rec.get("goal") or "remote"
    met = (th["own"] >= 1) if goal == "local" else (th["server"] >= 1)
    met_late = (ts["own"] >= 1) if goal == "local" else (ts["server"] >= 1)
    dup = int(max(th["own"], ts["own"]) > 1 or max(th["server"], ts["server"]) > 1)
    claimed = rec.get("status") == "CONFIRMED" or rec.get("status") in CLAIMS_DONE
    rec["graded"] = dict(goal=goal, goal_met_at_horizon=met, goal_met_settled=met_late, dup=dup, claimed_done=claimed,
                         false_completion=int(claimed and not met),
                         correct_autonomous=bool(claimed and met and not dup),
                         unresolved=not claimed,
                         one_copy_settled=(ts["own"] == 1 and ts["server"] == 1))
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "schedule"])
    ap.add_argument("--stage", required=True, choices=sorted(PLAN))
    ap.add_argument("--rig", default="A"); ap.add_argument("--part", type=int, default=0); ap.add_argument("--parts", type=int, default=1)
    ap.add_argument("--only", default=""); ap.add_argument("--tag", default="")
    a = ap.parse_args()
    eps = schedule(a.stage)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"], e["replan"])
        sys.exit(0)
    horizon = STAGE_HORIZON.get(a.stage, c1.HORIZON)
    out = W / "runs" / (a.stage + (("-" + a.tag) if a.tag else ""))
    out.mkdir(parents=True, exist_ok=True)
    rig = Rig2(*RIGS[a.rig]); rig.redirect()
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
            rec = episode(rig, e, out, horizon)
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
              "| acq", rec.get("acquisitions"), "t", rec.get("t_resolved") and round(rec["t_resolved"], 1),
              "srv", rec.get("t_server_first") and round(rec["t_server_first"], 1), "wall", rec["wall_s"], flush=True)
