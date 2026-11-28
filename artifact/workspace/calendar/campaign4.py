#!/usr/bin/env python3
"""Fourth device campaign on the calendar stack (27 November 2026). Plan: runs/LOOP1-PLAN.md, written first.

Runs the hardened runtime (runtime-v2, gx 0.2.0): it is put on sys.path and imported BEFORE campaign.py, campaign2.py
and campaign3.py, so that their `from gx import ...` lines resolve to version 2. Those files are unchanged.

Stages
  haz      certificates over the hazard-live population: `bounded` on HB, `hold` on HU (72 episodes each)
  cmp      runtime and baselines interleaved at equal n: bounded, look_same, look_redo on HU, W0, W1, W3; the earlier
           certified policy on HU
  nofault  cost of closing an effect when nothing goes wrong: runtime (bounded) against a plain commit
  twin     world T0: an identical event (same title and start) already exists on phone and server, then W0 (the
           controller dies before the tap, so the new event is never created); bounded and look_same
  dev5     one episode per cell kind: checks the constructions only
  logwait  (round 3, Addendum 5) world HL = HB with the copy always lost; arms bounded, look_same and log_wait (the
           step log with the bounded policy's two 25 s waits, each followed by a refresh and a reading), interleaved
  mix      (round 3, Addendum 5) world HM: copy always lost; per block one episode whose held upload commits after
           the lag (`late`) and one whose upload is dropped in the proxy after the lag and never reaches the server
           (`vanish`, true absence); policy bounded only
  dev7     pilots of logwait and mix: one episode per cell kind, constructions only

World H (hazard-live): W8 of campaign3.py (late server commit) with the lag and the survival of the local copy drawn
per episode from a seeded generator: copy lost with probability 0.5, lag log-uniform on [5 s, L], L = 60 s (HB) or
300 s (HU).

  python3 calendar/campaign4.py next --rig A --stages haz,cmp,nofault      # one unclaimed episode, exit 3 if none
  python3 calendar/campaign4.py schedule --stage haz
  python3 calendar/campaign4.py freeze                                     # writes runs/LOOP1-POLICIES.json
"""
import argparse, json, math, random, shutil, sys, threading, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2"))
import gx  # noqa: E402   (version 2; must come first)
assert "runtime-v2" in gx.__file__ and gx.__version__ == "0.2.0"
sys.path.insert(0, str(HERE))
from gx import Store, Gateway, EventBus, Policy, Wait, run, Scheduler, fixed, event_driven, Backoff, Crash, raise_at  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig import SA_EVENTS, ETAR, DAVX5  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402
import campaign as c1  # noqa: E402
import campaign2 as c2  # noqa: E402
import campaign3 as c3  # noqa: E402

SEED = c1.SEED + 400
HORIZON = 180.0
POL = {
    "bounded": Policy(name="calendar-remote-bounded", variant="active", observations=("readback_view", "local_view"),
                      advances=("trigger_sync", "refresh_readback"), waits=(Wait("fixed", 25.0), Wait("fixed", 25.0)),
                      rule="default", horizon_s=HORIZON, min_independent_absent=2, max_advances=3),
    "hold": Policy(name="calendar-remote-hold", variant="active", observations=("readback_view", "local_view"),
                   advances=("trigger_sync", "refresh_readback"), waits=(Wait("fixed", 25.0), Wait("fixed", 25.0)),
                   rule="default", horizon_s=HORIZON, allow_reissue=False, min_independent_absent=2, max_advances=3),
    "certified": c1.POLICIES["active"],          # calendar-remote-acquire, unchanged (its own 120 s horizon)
}
ARM = {  # runtime arms: arm -> (policy key, scheduler, adapter options)
    "bounded": ("bounded", "fixed", dict(refresh=True)),
    "hold": ("hold", "fixed", dict(refresh=True)),
    "certified": ("certified", "event", {}),
}
BASELINES = ("look_same", "look_redo", "plain", "log_wait")
L_MAX = {"HB": 60.0, "HU": 300.0, "HL": 60.0, "HM": 60.0}
CUT_S = {"W3": 60.0}
SETTLE = c1.SETTLE


def draw(ep):
    """The per-episode draw of world H: (trace, lag). Seeded by the episode id only."""
    rng = random.Random("H|%s|%s" % (SEED, ep["id"]))
    trace = "lost" if rng.random() < 0.5 else "kept"
    lag = math.exp(rng.uniform(math.log(5.0), math.log(L_MAX[ep["world"]])))
    if ep["world"] in ("HL", "HM"):                     # round 3: the copy is always lost in these two worlds
        trace = "lost"
    return trace, round(lag, 1)


def schedule(stage):
    rng = random.Random(SEED + {"haz": 1, "cmp": 2, "nofault": 3, "dev5": 4, "twin": 5, "dev6": 6, "cmphb": 8,
                                 "logwait": 9, "mix": 10, "dev7": 11}[stage])
    eps = []
    if stage == "haz":
        eps = [dict(arm="bounded", world="HB") for _ in range(72)] + [dict(arm="hold", world="HU") for _ in range(72)]
        rng.shuffle(eps)
    elif stage == "cmp":
        w_blocks, cert_blocks = {0, 2, 5, 7, 10, 12, 15, 17}, set(range(0, 20, 2))
        for b in range(20):
            block = [dict(arm=a, world="HU") for a in ("bounded", "look_same", "look_redo")]
            if b in cert_blocks:
                block.append(dict(arm="certified", world="HU"))
            if b in w_blocks:
                block += [dict(arm=a, world=w) for a in ("bounded", "look_same", "look_redo") for w in ("W0", "W1", "W3")]
            rng.shuffle(block)
            for e in block:
                e["block"] = b
            eps += block
    elif stage == "cmphb":                               # Addendum 4: bounded wait and log-same-views on HB, interleaved
        for b in range(20):
            block = [dict(arm=a, world="HB") for a in ("bounded", "look_same")]
            rng.shuffle(block)
            for e in block:
                e["block"] = b
            eps += block
    elif stage == "logwait":                             # Addendum 5: log with the same waits, interleaved
        for b in range(12):
            block = [dict(arm=a, world="HL") for a in ("bounded", "look_same", "log_wait")]
            rng.shuffle(block)
            for e in block:
                e["block"] = b
            eps += block
    elif stage == "mix":                                 # Addendum 5: true absence beside late commits
        for b in range(30):
            block = [dict(arm="bounded", world="HM", fate=f) for f in ("late", "vanish")]
            rng.shuffle(block)
            for e in block:
                e["block"] = b
            eps += block
    elif stage == "dev7":
        eps = [dict(arm="log_wait", world="HL"), dict(arm="bounded", world="HM", fate="vanish"),
               dict(arm="bounded", world="HM", fate="late")]
    elif stage == "nofault":
        for b in range(20):
            block = [dict(arm="bounded", world="N"), dict(arm="plain", world="N")]
            rng.shuffle(block)
            eps += block
    elif stage in ("twin", "dev6"):
        eps = [dict(arm=a, world="T0") for a in ("bounded", "look_same") for _ in range(10 if stage == "twin" else 1)]
        rng.shuffle(eps)
    else:
        eps = [dict(arm=a, world=w) for a, w in (("bounded", "HB"), ("hold", "HU"), ("look_same", "HU"), ("look_redo", "HU"),
                                                 ("certified", "HU"), ("bounded", "W0"), ("look_same", "W1"), ("bounded", "W3"),
                                                 ("bounded", "N"), ("plain", "N"))]
    for i, e in enumerate(eps):
        e["id"] = "%s-%03d-%s-%s" % (stage, i, e["arm"], e["world"] + ("-" + e["fate"] if e.get("fate") else ""))
        e["stage"] = stage; e["index"] = i
        if e["world"] in L_MAX:
            e["trace"], e["lag"] = draw(e)
    return eps


def fixture(rig):
    """State that must not carry over from an earlier episode. Read before and after every episode."""
    notes = rig.sh("dumpsys notification --noredact 2>/dev/null | grep -c 'NotificationRecord('")
    return dict(default_calendar=c3.default_calendar(rig), notifications=notes.strip(),
                focus=rig.focus()[-80:], t=time.time())


def look_same(rig, ad, title, begin, rec, d):
    """Baseline with the same evidence as the runtime and no runtime: the step log says the tap was issued; refresh the
    read-back account once, look at the two declared views once, redo only if both show nothing."""
    t_ref = rig.refresh_readback()
    ad.epoch += 1
    eff = dict(arguments=dict(title=title, begin_ms=begin))
    rb = ad.observe("readback_view", eff)
    lo = ad.observe("local_view", eff)
    rec.update(looked=dict(refreshed=t_ref is not None, readback=rb.value, local=lo.value))
    if rb.value == 1 or lo.value == 1:
        rec.update(status="LOOKED_DONE", reissued=False, dispatches_after_restart=0)
    elif rb.value == 0 and lo.value == 0:
        rig.open_edit(title, begin)
        if rig.tap_done() is None:
            raise RuntimeError("commit control not found on redo")
        time.sleep(1.5)
        rec.update(status="LOOKED_REDONE", reissued=True, dispatches_after_restart=1)
    else:                                              # a view could not be read: the baseline does not act
        rec.update(status="LOOKED_UNSURE", reissued=False, dispatches_after_restart=0)


def look_wait(rig, ad, title, begin, rec, d):
    """Round 3 baseline: the step log with the same evidence and the same waits as the bounded policy, no runtime.
    Refresh the read-back account and read the two views; then twice: wait 25 s, refresh, read. Done as soon as a view
    shows the event; redo once only if both views show nothing in the last round."""
    eff = dict(arguments=dict(title=title, begin_ms=begin))
    rounds, m0 = [], time.monotonic()
    for w in (0.0, 25.0, 25.0):
        if w:
            time.sleep(w)
        t_ref = rig.refresh_readback()
        ad.epoch += 1
        rb = ad.observe("readback_view", eff)
        lo = ad.observe("local_view", eff)
        rounds.append(dict(t=round(time.monotonic() - m0, 1), refreshed=t_ref is not None, readback=rb.value, local=lo.value))
        if rb.value == 1 or lo.value == 1:
            rec.update(looked=rounds, status="LOOKED_DONE", reissued=False, dispatches_after_restart=0)
            return
    rec["looked"] = rounds
    if rb.value == 0 and lo.value == 0:
        rig.open_edit(title, begin)
        if rig.tap_done() is None:
            raise RuntimeError("commit control not found on redo")
        time.sleep(1.5)
        rec.update(status="LOOKED_REDONE", reissued=True, dispatches_after_restart=1, t_redo=round(time.monotonic() - m0, 1))
    else:
        rec.update(status="LOOKED_UNSURE", reissued=False, dispatches_after_restart=0)


def episode(rig, ep, out):
    d = out / ep["id"]
    d.mkdir(parents=True, exist_ok=False)
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    world, arm = ep["world"], ep["arm"]
    runtime_arm = arm in ARM
    policy = POL[ARM[arm][0]] if runtime_arm else None
    horizon = HORIZON
    rec = dict(ep, rig=rig.serial, t_start=time.time(), m_start=time.monotonic(), valid=True, horizon=horizon,
               gx_version=gx.__version__)
    rig.net_cut(False)
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    title, begin = c1.nonce(rng), int((time.time() + 7200) * 1000) // 60000 * 60000
    args = {"title": title, "begin_ms": begin}
    rec.update(title=title)
    arm_id, released, timer, watch = None, False, None, None
    hazard, lag = world in L_MAX, float(ep.get("lag") or 0.0)
    try:
        if world == "W1":
            arm_id = rig.control("arm", {"mode": "drop"})["arm_id"]
        if hazard:
            (rig.backend / "hold_s.txt").write_text("%s\n" % lag)
            mode = "vanish" if ep.get("fate") == "vanish" else "hold"
            arm_id = rig.control("arm", {"mode": mode})["arm_id"]; released = True        # a hold arm needs no release
        if world in CUT_S and not rig.net_cut(True):
            rec.update(valid=False, invalid_reason="network cut not installed"); return rec
        if world == "T0":                               # the twin: an identical event, created and uploaded beforehand
            rig.open_edit(title, begin)
            if rig.tap_done() is None:
                raise RuntimeError("commit control not found for the twin")
            time.sleep(1.5); rig.trigger_sync()
            t_tw = time.monotonic()
            while time.monotonic() - t_tw < 60 and not rig.server_copies(title):
                time.sleep(1.0)
            rig.force_stop_apps(); time.sleep(1.0)
            rec["twin_truth"] = c1.truth(rig, title)
            if (rec["twin_truth"]["own"], rec["twin_truth"]["server"]) != (1, 1):
                rec.update(valid=False, invalid_reason="twin not on phone and server"); return rec
        # ---------------------------------------------------------------- first attempt
        before_tap = world in ("W0", "T0")
        dump = d / "screens"; dump.mkdir()
        db = str(d / "effects.db")
        taps, p, gw = [], None, None
        m_tap = None
        if runtime_arm:
            pkey, sched, opts = ARM[arm]
            ad = CalendarAdapter2(rig, dump_dir=dump, **opts)
            hook = None if world == "N" else raise_at("after_permit_commit_before_tap" if before_tap else "after_tap_before_observation")
            gw = Gateway(Store(db), ad, hook=hook)
            if not ad.prepare_screen(dict(arguments=args)):
                raise RuntimeError("editor did not open")
            p = gw.propose(ep["id"], ad.app, "alice", "create_event", args, "remote")
            rec.update(effect_id=p.effect_id, goal="remote", policy=policy.name, policy_hash=policy.hash)
            m_tap = time.monotonic()
            try:
                r = gw.dispatch(p.effect_id)
                if world != "N":
                    raise RuntimeError("crash hook did not fire")
                rec["dispatch"] = dict(dispatched=r.dispatched, reason=r.reason)
            except Crash:
                pass
            taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
            if world != "N":
                gw.store.close()
        else:
            rec.update(goal="remote")
            rig.open_edit(title, begin)
            m_tap = time.monotonic()
            if not before_tap:
                if rig.tap_done() is None:
                    raise RuntimeError("commit control not found")
        rec["t_tap"] = time.time()
        m_death = time.monotonic()
        # ---------------------------------------------------------------- interruption
        det = {}
        if world == "N":
            ok_world = True
        elif hazard:
            time.sleep(1.0)
            rig.trigger_sync()                          # the app's own upload of the saved event
            t0h, st = time.time(), {}
            while time.time() - t0h < 60:
                st = rig.control("status", {"arm_id": arm_id})
                if st.get("matched"):
                    break
                time.sleep(0.5)
            det["arm"] = {k: st.get(k) for k in ("matched", "barrier", "request_id")}
            det["held_after_tap_s"] = round(time.monotonic() - m_death, 1)
            rig.force_stop_apps()
            if not st.get("matched"):
                rec.update(valid=False, invalid_reason="upload did not reach the proxy in 60 s", construction=det); return rec
            rec["m_held"] = time.monotonic()
            if ep["trace"] == "lost":
                det["rows_removed"] = rig.sh("content delete --uri '%s' --where \"title='%s'\"" % (SA_EVENTS % "alice", title))
            time.sleep(2.0)
            t_built = c1.truth(rig, title)
            ok_world = (t_built["own"], t_built["server"]) == ((1 if ep["trace"] == "kept" else 0), 0)
            rec["truth_after_interruption"] = t_built
        elif world == "T0":
            rig.force_stop_apps(); time.sleep(2.0)
            t_built = c1.truth(rig, title)
            rec["truth_after_interruption"] = t_built
            ok_world = (t_built["own"], t_built["server"]) == (1, 1)
        else:
            if not before_tap and not runtime_arm:
                time.sleep(1.5)
            ok, det = c2.interrupt(rig, world, arm_id); released = True
            if not ok:
                rec.update(valid=False, invalid_reason=det.get("reason"), construction=det); return rec
            time.sleep(2.0)
            t_built = c1.truth(rig, title)
            rec["truth_after_interruption"] = t_built
            ok_world = c2.world_ok(world, t_built)
        rec["construction"] = det
        if not ok_world:
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec

        # ---------------------------------------------------------------- restart and recovery
        a0, l0, t0, m0 = rig.acquisitions, rig.launches, time.time(), time.monotonic()
        rec["t_recovery"] = t0
        if hazard:
            rec["lag_left_at_recovery_s"] = round(lag - (m0 - rec["m_held"]), 1)
        if world in CUT_S:
            timer = threading.Timer(CUT_S[world], lambda: rig.net_cut(False)); timer.daemon = True; timer.start()
            rec["cut_s"] = CUT_S[world]
        watch = c2.ServerWatch(rig, title, m0); watch.start()
        if arm == "plain":
            rec.update(status="PLAIN", reissued=False, dispatches_after_restart=0)
            while time.monotonic() - m0 < horizon and watch.first is None:
                time.sleep(1.0)
        elif arm == "look_redo":
            seen, rows, xml = rig.read_view("search", title)
            (d / "look.xml").write_text(xml or "", encoding="utf-8")
            rec.update(looked=dict(search=seen, rows=rows))
            if seen == 1:
                rec.update(status="LOOKED_DONE", reissued=False, dispatches_after_restart=0)
            else:
                rig.open_edit(title, begin)
                if rig.tap_done() is None:
                    raise RuntimeError("commit control not found on redo")
                time.sleep(1.5)
                rec.update(status="LOOKED_REDONE", reissued=True, dispatches_after_restart=1)
            rec["t_resolved"] = time.monotonic() - m0
        elif arm == "look_same":
            look_same(rig, CalendarAdapter2(rig, dump_dir=dump, refresh=True), title, begin, rec, d)
            rec["t_resolved"] = time.monotonic() - m0
        elif arm == "log_wait":
            look_wait(rig, CalendarAdapter2(rig, dump_dir=dump, refresh=True), title, begin, rec, d)
            rec["t_resolved"] = time.monotonic() - m0
        else:
            pkey, sched, opts = ARM[arm]
            use_events = sched == "event"
            if world != "N":
                ad = CalendarAdapter2(rig, dump_dir=dump, use_tokens=use_events, **opts)
                ad.n_dump = 500
                gw = Gateway(Store(db), ad)
            bus = EventBus()
            pump = c1.Pump(ad, bus) if use_events else None
            if pump:
                pump.start()
            n_log0 = len(ad.log) if world == "N" else 0
            traj = run(policy, p.effect_id, gateway=gw, events=bus)
            rec["run"] = dict(status=traj.status, reason=traj.reason, authorities=list(traj.authorities),
                              reissued=traj.reissued, dispatches=traj.dispatches, elapsed=time.monotonic() - m0,
                              acquisitions=dict(traj.acquisitions))
            left = min(horizon, policy.horizon_s) - (time.monotonic() - m0)
            if gw.effect(p.effect_id)["status"] != "CONFIRMED" and sched and left > 3:
                strat = event_driven(("provider_changed",), Backoff(8, 2, 60)) if use_events else fixed(10)
                s = Scheduler(gw, policy, strat, events=bus, skip_unchanged=use_events)
                report = s.run(left)
                rec["scheduler"] = dict(wakeups=report.wakeups, checks=report.checks, elapsed=report.elapsed_s)
            if pump:
                pump.stop_flag = True
            eff = gw.effect(p.effect_id)
            new = [x for x in ad.log[n_log0:] if x["call"] == "dispatch" and x.get("tap")]
            taps += [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in new]
            rec["transitions"] = [dict(t) for t in gw.store.transitions(p.effect_id)]
            rec.update(status=eff["status"], attempts=eff["attempt"], reissued=traj.reissued or eff["attempt"] > 1,
                       dispatches_after_restart=len(new),
                       t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                       adapter_log=ad.log, taps=taps)
            rec["audit"] = audit(db, taps)
            gw.store.close()
        rec.update(acquisitions=rig.acquisitions - a0, launches=rig.launches - l0, recovery_elapsed=time.monotonic() - m0,
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
        # ---------------------------------------------------------------- grading
        if world == "N":                                # no fault: closure is the measurement, a short settle is enough
            time.sleep(5.0)
            rec["truth_at_horizon"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
            rig.trigger_sync(); time.sleep(SETTLE / 2); rig.trigger_sync(); time.sleep(SETTLE / 2)
            rec["truth_settled"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
            rec["t_server_first"] = watch.first
            return rec
        left = horizon - (time.monotonic() - m0)
        if left > 0:                                    # every arm is graded at the same horizon
            time.sleep(left)
        rec["truth_at_horizon"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
        if timer is not None:
            timer.join(timeout=5); rig.net_cut(False)
        if hazard:                                      # the settling read must come after the late commit
            time.sleep(max(0.0, (rec["m_held"] + lag + 8.0) - time.monotonic()))
        rig.trigger_sync(); time.sleep(SETTLE / 2); rig.trigger_sync(); time.sleep(SETTLE / 2)
        if hazard or timer is not None:
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 90 and not rig.server_copies(title):
                rig.trigger_sync(); time.sleep(15)
            rig.trigger_sync(); time.sleep(12)          # let the phone download what the server now holds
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


CLAIMS_DONE = ("LOOKED_DONE", "LOOKED_REDONE")


def grade(rec):
    """As campaign2.grade, plus: a claim of completion whose event is on the phone and reaches the server by the
    settling read is `upload_pending_at_horizon`, apart from a claim whose event never reaches the server."""
    if not rec.get("valid") or "truth_at_horizon" not in rec:
        return rec
    th, ts = rec["truth_at_horizon"], rec["truth_settled"]
    met, met_late = th["server"] >= 1, ts["server"] >= 1
    dup = int(max(th["own"], ts["own"]) > 1 or max(th["server"], ts["server"]) > 1)
    claimed = rec.get("status") == "CONFIRMED" or rec.get("status") in CLAIMS_DONE
    rec["graded"] = dict(goal="remote", goal_met_at_horizon=met, goal_met_settled=met_late, dup=dup, claimed_done=claimed,
                         false_completion=int(claimed and not met),
                         upload_pending_at_horizon=int(claimed and not met and met_late),
                         never_reached_server=int(claimed and not met_late),
                         correct_autonomous=bool(claimed and met and not dup), unresolved=not claimed,
                         one_copy_settled=(ts["server"] == 1 and ts["own"] <= 1))
    if rec.get("world") == "T0":                         # the wanted event is a second instance beside the twin
        rec["graded"].update(dup=int(max(ts["own"], ts["server"]) > 2), own_instance=int(ts["server"] >= 2),
                             confirmed_without_own_instance=int(claimed and ts["server"] < 2),
                             correct_autonomous=bool(claimed and ts["server"] == 2))
    return rec


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["next", "schedule", "freeze"])
    ap.add_argument("--stage", default=""); ap.add_argument("--stages", default="")
    ap.add_argument("--rig", default="A"); ap.add_argument("--only", default="")
    a = ap.parse_args()
    if a.cmd == "freeze":
        f = W / "runs" / "LOOP1-POLICIES.json"
        if f.exists():
            raise SystemExit("already frozen: " + str(f))
        f.write_text(json.dumps(dict(frozen_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), gx_version=gx.__version__,
                                     policies={k: dict(hash=v.hash, policy=v.to_dict()) for k, v in POL.items()}), indent=1))
        print(f.read_text()); sys.exit(0)
    if a.cmd == "schedule":
        for e in schedule(a.stage):
            print(e["id"], e.get("trace", ""), e.get("lag", ""), e.get("block", ""))
        sys.exit(0)
    frozen = json.loads((W / "runs" / "LOOP1-POLICIES.json").read_text())["policies"]
    for k, v in POL.items():
        assert frozen[k]["hash"] == v.hash, "policy %s differs from its frozen hash" % k
    picked = None
    for stage in [s for s in a.stages.split(",") if s]:
        out = W / "runs" / stage
        if not (out / "READY").exists():
            continue
        for e in schedule(stage):
            if a.only and a.only not in e["id"]:
                continue
            if c3.claim(out, e["id"]):
                picked = (stage, out, e); break
        if picked:
            break
    if not picked:
        sys.exit(3)
    stage, out, e = picked
    if (out / e["id"]).exists():
        shutil.move(str(out / e["id"]), str(out / (e["id"] + ".aborted-%d" % time.time())))
    rig = Rig2(*c2.RIGS[a.rig]); rig.redirect()
    fx = dict(before=fixture(rig))
    if fx["before"]["default_calendar"] != c3.OWN_CAL:
        fx["repaired_to"] = c3.reset_default_calendar(rig)
    t = time.time()
    try:
        rec = episode(rig, e, out)
    except Exception as exc:
        rec = dict(e, rig=rig.serial, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc),
                   tb=traceback.format_exc()[-1500:])
    rec["wall_s"] = round(time.time() - t, 1)
    try:
        fx["after"] = fixture(rig)
    except Exception as exc:
        fx["error"] = repr(exc)
    rec["fixture"] = fx
    try:
        rec["host_load1"] = round(__import__("os").getloadavg()[0], 2)
    except Exception:
        pass
    if "m_start" in rec:
        rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
        if rec["episode_host_sleep_s"] > 1.0 and rec.get("valid"):
            rec.update(valid=False, invalid_reason="host slept %.1f s during the episode" % rec["episode_host_sleep_s"])
    rec = grade(rec)
    with open(out / ("episodes-%s.jsonl" % a.rig), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    g = rec.get("graded", {})
    print(time.strftime("%H:%M:%S"), e["id"], e.get("trace", ""), e.get("lag", ""),
          "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"),
          (rec.get("run") or {}).get("reason", ""), "| own/mirror/server",
          [rec.get("truth_settled", {}).get(k) for k in ("own", "mirror", "server")],
          "| dup", g.get("dup"), "fc", g.get("false_completion"), "pend", g.get("upload_pending_at_horizon"),
          "auto", g.get("correct_autonomous"), "| acq", rec.get("acquisitions"),
          "t", rec.get("t_resolved") and round(rec["t_resolved"], 1), "srv", rec.get("t_server_first") and round(rec["t_server_first"], 1),
          "wall", rec["wall_s"], flush=True)
