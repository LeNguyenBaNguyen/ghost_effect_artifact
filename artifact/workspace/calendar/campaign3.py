#!/usr/bin/env python3
"""Third device campaign on the calendar stack (26 and 27 November 2026). Plan: runs/CERT3-PLAN.md, written first.

campaign.py and campaign2.py are unchanged and imported. The three frozen policies are used with the same hashes.

Stages
  cert3  extension of the per-world certification (cert2): the same episode function (campaign2.episode), the same
         worlds and arms, new seeds. 58 more episodes per world for the remote-goal policy, 52 for the local-goal one.
  late   late-commit worlds, outside the certified family (15 episodes per cell)
  late2  follow-up designed after a dev3 pilot (addendum of runs/CERT3-PLAN.md): W8 with the copy lost, the certified
         policy at a 15 s lag, and the refresh policy of the acquisition stage at 15 s and 190 s
  dev3   one episode per cell of `late`: checks the constructions; no policy is tuned on it

Late-commit worlds
  W7  late tap. The controller dies after the permit commit while the commit tap is in flight. The tap lands on the
      phone `lag` seconds after the death (a detached `input tap` at the DONE coordinates). The apps are not stopped.
      The controller returns RESTART_S after its death.
  W8  late server commit. The controller dies after the tap. The event is saved on the phone, the app's upload leaves
      the phone and is held in the proxy for `lag` seconds before the server receives it, and the reply is lost. The
      apps are force-stopped. trace=kept: the phone keeps its local copy. trace=lost: the row is removed from the
      calendar provider (as a storage reset would), so nothing on the phone shows the operation.

Workers take episodes dynamically: an episode is claimed by creating runs/<stage>/claims/<id>. One process per episode:
  python3 calendar/campaign3.py next --rig A --stages late,cert3      # runs one unclaimed episode, exit 3 if none
  python3 calendar/campaign3.py schedule --stage late
"""
import argparse, json, os, random, shutil, sys, threading, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, EventBus, run, Scheduler, fixed, event_driven, Backoff, Crash, raise_at  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig import SA_EVENTS, ETAR  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402
import campaign as c1  # noqa: E402
import campaign2 as c2  # noqa: E402

SEED = c1.SEED + 300
RESTART_S = 5.0
W7_LAGS, W8_LAGS = (2, 12, 25, 60), (40, 190)
CERT3 = [("active_event", w, 58) for w in ("W0", "W1", "W2", "W3", "W4", "W5", "W6")] + [("local", w, 52) for w in ("W0", "W1", "W2", "W5")]


def late_cells(n):
    cells = [(arm, "W7", lag, "", n) for arm in ("local", "active_event") for lag in W7_LAGS]
    cells += [("active_event", "W8", lag, trace, n) for trace in ("kept", "lost") for lag in W8_LAGS]
    return cells


LATE2 = [("active_event", "W8", 15, "lost", 15), ("refresh", "W8", 15, "lost", 15), ("refresh", "W8", 190, "lost", 15)]


def schedule(stage):
    rng = random.Random(SEED + {"cert3": 1, "late": 2, "dev3": 3, "late2": 4, "dev4": 5}[stage])
    eps = []
    if stage in ("late2", "dev4"):
        for arm, world, lag, trace, n in LATE2:
            for i in range(n if stage == "late2" else 1):
                eps.append(dict(arm=arm, world=world, lag=lag, trace=trace, replan=("none", "reword", "newkey")[i % 3]))
    elif stage == "cert3":
        for arm, world, n in CERT3:
            for i in range(n):
                eps.append(dict(arm=arm, world=world, replan=("none", "reword", "newkey")[i % 3]))
    else:
        for arm, world, lag, trace, n in late_cells(15 if stage == "late" else 1):
            for i in range(n):
                eps.append(dict(arm=arm, world=world, lag=lag, trace=trace, replan=("none", "reword", "newkey")[i % 3]))
    rng.shuffle(eps)
    for i, e in enumerate(eps):
        cell = e["world"] + (("-%s%d" % (e["trace"][:1] or "t", e["lag"])) if "lag" in e else "")
        e["id"] = "%s-%03d-%s-%s" % (stage, i, e["arm"], cell); e["stage"] = stage; e["index"] = i
    # replacement episodes for those that ran on a rig whose fixture an earlier episode had broken (same cell, new id)
    rerun = W / "runs" / stage / "RERUN.txt"
    if rerun.exists():
        ids = [l.strip() for l in rerun.read_text().splitlines() if l.strip() and not l.startswith("#")]
        for e in [dict(x) for x in eps if x["id"] in ids]:
            e["replaces"] = e["id"]; e["id"] = e["id"] + "-rerun"; e["index"] = len(eps)
            eps.append(e)
    return eps


PREF = "/data/data/ws.xsoh.etar/shared_prefs/com.android.calendar_preferences.xml"
OWN_CAL = "alice/alice/cal"


def default_calendar(rig):
    """Fixture: the calendar that the calendar app uses for a new event (its own preference file)."""
    out = rig.sh("grep -o 'preference_defaultCalendar\">[^<]*' " + PREF)
    return out.split(">")[-1].strip() if out else ""


def reset_default_calendar(rig):
    """Fixture repair, added on 26 November at 22:00 after a late tap of stage `late` had opened the editor of the
    read-back copy and the app had made the read-back calendar its default (runs/late/CARRYOVER.md). Restores the
    user's own calendar as the default for new events. Called before an episode only, never during one."""
    rig.sh("am force-stop " + ETAR)
    rig.sh("sed 's#preference_defaultCalendar\">[^<]*<#preference_defaultCalendar\">%s<#' %s > /data/local/tmp/gx_pref.xml && "
           "cat /data/local/tmp/gx_pref.xml > %s; rm -f /data/local/tmp/gx_pref.xml" % (OWN_CAL, PREF, PREF))
    return default_calendar(rig)


class FocusWatch(threading.Thread):
    """Grading only: which window had the focus when the late tap landed, and when the device says it landed."""

    def __init__(self, rig, m_fire):
        super().__init__(daemon=True); self.rig, self.m_fire, self.out = rig, m_fire, {}

    def run(self):
        time.sleep(max(0.0, self.m_fire - 0.4 - time.monotonic()))
        try:
            self.out["focus_before"] = self.rig.focus()[-110:]
            time.sleep(max(0.0, self.m_fire + 2.0 - time.monotonic()))
            self.out["focus_after"] = self.rig.focus()[-110:]
            self.out["device_done"] = self.rig.sh("cat /sdcard/gx_late_tap.txt 2>/dev/null")
        except Exception as exc:
            self.out["error"] = repr(exc)


def episode_late(rig, ep, out, horizon):
    d = out / ep["id"]
    d.mkdir(parents=True, exist_ok=False)
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    rec = dict(ep, rig=rig.serial, t_start=time.time(), m_start=time.monotonic(), valid=True, horizon=horizon)
    world, lag = ep["world"], float(ep["lag"])
    rig.net_cut(False)
    rig.sh("rm -f /sdcard/gx_late_tap.txt")
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    title, begin = c1.nonce(rng), int((time.time() + 7200) * 1000) // 60000 * 60000
    args = {"title": title, "begin_ms": begin}
    rec.update(title=title)
    goal, pkey, sched, opts = c2.ARM[ep["arm"]]
    policy = c2.POL[pkey]
    arm_id, watch, fwatch = None, None, None
    try:
        if world == "W8":
            (rig.backend / "hold_s.txt").write_text("%s\n" % lag)
            arm_id = rig.control("arm", {"mode": "hold"})["arm_id"]
        dump = d / "screens"; dump.mkdir()
        ad = CalendarAdapter2(rig, dump_dir=dump, **opts)
        db = str(d / "effects.db")
        gw = Gateway(Store(db), ad, hook=raise_at("after_permit_commit_before_tap" if world == "W7" else "after_tap_before_observation"))
        if not ad.prepare_screen(dict(arguments=args)):
            raise RuntimeError("editor did not open")
        done_at = None
        if world == "W7":                               # where the in-flight tap will land
            _, nodes = rig.nodes()
            for n in nodes:
                if n.get("package") == ETAR and (n.get("resource-id") or "").endswith("/action_done"):
                    import re
                    x1, y1, x2, y2 = map(int, re.findall(r"\d+", n.get("bounds")))
                    done_at = ((x1 + x2) // 2, (y1 + y2) // 2)
            if done_at is None:
                raise RuntimeError("commit control not found")
        p = gw.propose(ep["id"], ad.app, "alice", "create_event", args, goal)
        rec.update(effect_id=p.effect_id, goal=goal, policy=policy.name, policy_hash=policy.hash)
        try:
            gw.dispatch(p.effect_id)
            raise RuntimeError("crash hook did not fire")
        except Crash:
            pass
        m_death = time.monotonic()
        rec["t_death"] = time.time()
        taps = [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
        gw.store.close()
        det = {}
        if world == "W7":
            # the tap of attempt 1 is in flight: it fires on the phone `lag` seconds after the controller died
            rig.sh("nohup sh -c 'sleep %.1f; input tap %d %d; date +%%s.%%N > /sdcard/gx_late_tap.txt' >/dev/null 2>&1 &"
                   % (max(0.0, lag - (time.monotonic() - m_death)), done_at[0], done_at[1]))
            taps.append(dict(effect_id=p.effect_id, attempt=1, late=True))
            det["late_tap_at"] = list(done_at)
            fwatch = FocusWatch(rig, m_death + lag); fwatch.start()
            time.sleep(max(0.0, RESTART_S - (time.monotonic() - m_death)))
            t_built = c1.truth(rig, title)
            ok_world = (min(t_built["own"], 1) == (1 if lag < RESTART_S else 0)) and t_built["own"] <= 1
        else:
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
            if ep["trace"] == "lost":
                det["rows_removed"] = rig.sh("content delete --uri '%s' --where \"title='%s'\"" % (SA_EVENTS % "alice", title))
            time.sleep(2.0)
            t_built = c1.truth(rig, title)
            ok_world = (t_built["own"], t_built["server"]) == ((1 if ep["trace"] == "kept" else 0), 0)
        rec["construction"] = det
        rec["truth_after_interruption"] = t_built
        if not ok_world:
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec

        # ---------------------------------------------------------------- restart and recovery (as campaign2.episode)
        a0, l0, t0, m0 = rig.acquisitions, rig.launches, time.time(), time.monotonic()
        rec["t_recovery"] = t0
        rec["lag_after_recovery_s"] = round(lag - (m0 - m_death), 1) if world == "W7" else None
        watch = c2.ServerWatch(rig, title, m0); watch.start()
        use_events = sched == "event"
        ad = CalendarAdapter2(rig, dump_dir=dump, use_tokens=use_events, **opts)
        ad.n_dump = 500
        bus = EventBus()
        gw = Gateway(Store(db), ad)
        if ep["replan"] != "none":
            a2 = dict(args, title=(" " + title.lower() + " ") if ep["replan"] == "reword" else title)
            p2 = gw.propose(ep["id"] if ep["replan"] == "reword" else ep["id"] + "-replanned", ad.app, "alice",
                            "create_event", a2, goal, wording="create the event again")
            rec["replan_result"] = dict(resolution=p2.resolution, dispatchable=p2.dispatchable, same_effect=p2.effect_id == p.effect_id)
            if p2.dispatchable:
                r2 = gw.dispatch(p2.effect_id)
                rec["replan_result"]["dispatched"] = r2.dispatched
        pump = c1.Pump(ad, bus) if use_events else None
        if pump:
            pump.start()
        # An adapter error during recovery (for example: the commit control is gone because the late tap has already
        # pressed it) ends that controller process like any crash. The controller is restarted and recovers again.
        logs, restarts, authorities, any_reissue = [], [], [], False
        while True:
            try:
                traj = run(policy, p.effect_id, gateway=gw, events=bus)
                authorities += list(traj.authorities); any_reissue = any_reissue or traj.reissued
                break
            except RuntimeError as exc:
                restarts.append(dict(error=str(exc), t_rel=round(time.monotonic() - m0, 1), status=gw.effect(p.effect_id)["status"]))
                logs += ad.log
                if pump:
                    pump.stop_flag = True
                gw.store.close()
                if len(restarts) > 2:
                    raise
                time.sleep(RESTART_S)
                ad = CalendarAdapter2(rig, dump_dir=dump, use_tokens=use_events, **opts)
                ad.n_dump = 500 + 100 * len(restarts)
                bus = EventBus()
                gw = Gateway(Store(db), ad)
                pump = c1.Pump(ad, bus) if use_events else None
                if pump:
                    pump.start()
        rec["controller_restarts_on_adapter_error"] = restarts
        rec["run"] = dict(status=traj.status, reason=traj.reason, authorities=authorities,
                          reissued=any_reissue or traj.reissued, dispatches=traj.dispatches, elapsed=time.monotonic() - m0)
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
        logs += ad.log
        # a dispatch call that found no commit control sent no tap (the adapter logs it with tap None)
        taps += [dict(effect_id=p.effect_id, attempt=x["attempt"]) for x in logs if x["call"] == "dispatch" and x.get("tap")]
        rec["transitions"] = [dict(t) for t in gw.store.transitions(p.effect_id)]
        rec.update(status=eff["status"], attempts=eff["attempt"], reissued=any_reissue or eff["attempt"] > 1,
                   dispatches_after_restart=sum(1 for x in logs if x["call"] == "dispatch" and x.get("tap")),
                   dispatch_calls_without_tap=sum(1 for x in logs if x["call"] == "dispatch" and not x.get("tap")),
                   t_resolved=(time.monotonic() - m0) if eff["status"] == "CONFIRMED" else None,
                   adapter_log=logs, taps=taps)
        rec["audit"] = audit(db, taps)
        gw.store.close()
        rec.update(acquisitions=rig.acquisitions - a0, launches=rig.launches - l0, recovery_elapsed=time.monotonic() - m0,
                   host_sleep_s=round((time.time() - t0) - (time.monotonic() - m0), 2))
        # ---------------------------------------------------------------- grading
        if rec.get("status") != "CONFIRMED":
            left = horizon - (time.monotonic() - m0)
            if left > 0:
                time.sleep(left)
        rec["truth_at_horizon"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
        # the settling read must come after the late tap or the late commit, whatever the policy did
        time.sleep(max(0.0, (m_death + lag + 8.0) - time.monotonic()))
        rig.trigger_sync(); time.sleep(c2.SETTLE / 2); rig.trigger_sync(); time.sleep(c2.SETTLE / 2)
        if world == "W8":
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 90 and not rig.server_copies(title):
                rig.trigger_sync(); time.sleep(15)
            rig.trigger_sync(); time.sleep(12)          # let the phone download what the server now holds
            rec["settle_extra_s"] = round(time.monotonic() - t_wait, 1)
        rec["truth_settled"] = dict(c1.truth(rig, title), t_rel=time.monotonic() - m0)
        rec["t_server_first"] = watch.first
        if fwatch is not None:
            fwatch.join(timeout=5); rec["late_tap"] = fwatch.out
        return rec
    finally:
        if watch is not None:
            watch.stop_flag = True
        try:
            rig.net_cut(False)
        except Exception:
            pass


def claim(out, eid):
    try:
        (out / "claims").mkdir(parents=True, exist_ok=True)
        (out / "claims" / eid).mkdir(exist_ok=False)
        return True
    except FileExistsError:
        return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["next", "schedule"])
    ap.add_argument("--stage", default=""); ap.add_argument("--stages", default="")
    ap.add_argument("--rig", default="A"); ap.add_argument("--only", default="")
    a = ap.parse_args()
    if a.cmd == "schedule":
        for e in schedule(a.stage):
            print(e["id"], e["replan"])
        sys.exit(0)
    picked = None
    for stage in [s for s in a.stages.split(",") if s]:
        out = W / "runs" / stage
        if stage != "cert3" and not (out / "READY").exists():      # late, late2 and the pilots start only when released
            continue
        for e in schedule(stage):
            if a.only and a.only not in e["id"]:
                continue
            if claim(out, e["id"]):
                picked = (stage, out, e); break
        if picked:
            break
    if not picked:
        sys.exit(3)
    stage, out, e = picked
    if (out / e["id"]).exists():
        shutil.move(str(out / e["id"]), str(out / (e["id"] + ".aborted-%d" % time.time())))
    rig = Rig2(*c2.RIGS[a.rig]); rig.redirect()
    fixture = dict(default_calendar_before=default_calendar(rig))
    if fixture["default_calendar_before"] != OWN_CAL:
        fixture["repaired_to"] = reset_default_calendar(rig)
    t = time.time()
    try:
        rec = c2.episode(rig, e, out, c1.HORIZON) if stage == "cert3" else episode_late(rig, e, out, c1.HORIZON)
    except Exception as exc:
        rec = dict(e, rig=rig.serial, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc),
                   tb=traceback.format_exc()[-1200:])
    rec["wall_s"] = round(time.time() - t, 1)
    try:
        fixture["default_calendar_after"] = default_calendar(rig)
    except Exception as exc:
        fixture["error"] = repr(exc)
    rec["fixture"] = fixture
    if "m_start" in rec:
        rec["episode_host_sleep_s"] = round((time.time() - rec["t_start"]) - (time.monotonic() - rec["m_start"]), 2)
    rec = c2.grade(rec)
    with open(out / ("episodes-%s.jsonl" % a.rig), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    g = rec.get("graded", {})
    print(time.strftime("%H:%M:%S"), e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")), rec.get("status"),
          (rec.get("run") or {}).get("reason", ""), "replan", (rec.get("replan_result") or {}).get("resolution"),
          "| own/mirror/server", [rec.get("truth_settled", {}).get(k) for k in ("own", "mirror", "server")],
          "| dup", g.get("dup"), "fc", g.get("false_completion"), "auto", g.get("correct_autonomous"),
          "| acq", rec.get("acquisitions"), "t", rec.get("t_resolved") and round(rec["t_resolved"], 1),
          "srv", rec.get("t_server_first") and round(rec["t_server_first"], 1), "wall", rec["wall_s"], flush=True)
