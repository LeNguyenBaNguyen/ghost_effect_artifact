#!/usr/bin/env python3
"""User path on the device (stage `userpath`, 26 and 27 November 2026). Plan: runs/CERT3-PLAN.md.

Runtime version 2 (runtime-v2/: deadlines, expiry notices, abandon) on the calendar stack, goal `remote`, with the
frozen remote-goal policy (calendar-remote-acquire). The expiry notice is posted on the phone as an Android
notification (`cmd notification post`, one tag per notice). The decision is taken by a script. No participant.

Scenarios (one decision each)
  retry    the controller dies after the permit commit and before the tap (nothing is created), the apps are
           force-stopped, and the controller stays down past the effect's deadline. On return the effect is flagged
           expired. The script answers `retry`: a new attempt under the `user` authority.
  abandon  the phone has no route to the server. The controller dies after the tap (the event is saved on the phone
           and cannot upload), the apps are force-stopped, the controller returns at once and the deadline passes
           while the effect is pending. The script answers `abandon`. The network returns afterwards.
  keep     as `abandon`, and the script answers `keep` (the notice is acknowledged, nothing else is written).
Controller kills around the notice (cycled over the episodes of each scenario)
  k0  none
  k1  killed after the expiry flag and its notice are committed and before the notification is posted
  k2  killed after the notification is posted and before the notice is marked delivered
In `retry` episodes with k1 or k2 the controller is also restarted between the user's authority and the dispatch.

  python3 calendar/userpath.py run --rig E [--stage userpath|userpath-dev] [--only abandon]
"""
import argparse, json, random, re, sys, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, EventBus, Policy, Wait, run, Scheduler, fixed, Crash, ABANDONED  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402

class RigU(Rig2):
    """Rig2 whose debug-bridge calls do not read the terminal, so that a participant's typing reaches the prompt only."""

    def sh(self, cmd, timeout=60):
        import subprocess
        return subprocess.run(self.base + ["shell", cmd], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL).stdout.strip()


RIGS = {"A": ("emulator-5590", "backend-A"), "C": ("emulator-5594", "backend-C"), "D": ("emulator-5596", "backend-D"),
        "E": ("emulator-5598", "backend-E")}
SEED, HORIZON, SETTLE, RESTART_S = 20261125 + 400, 120.0, 25.0, 5.0
ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
POLICY = Policy(name="calendar-remote-acquire", variant="active", observations=("readback_view", "local_view"),
                advances=("trigger_sync",), waits=(Wait("fixed", 8.0),), rule="default", horizon_s=HORIZON,
                min_independent_absent=2, max_advances=3)
DEADLINE_S = {"late_controller": 15.0, "no_network": 75.0}
DOWN_S = {"late_controller": 20.0, "no_network": RESTART_S}
DECIDER = {"mode": "script", "participant": "", "log": None}
OPEN = ("PREPARED", "MAY_HAVE_DISPATCHED", "PENDING", "UNRESOLVED", "REISSUE_AUTHORIZED")


def schedule(stage):
    n = 10 if stage == "userpath" else 1
    rng = random.Random(SEED + (0 if stage == "userpath" else 1))
    eps = [dict(decision=dcs, kill="k%d" % ((i + j) % 3)) for j, dcs in enumerate(("retry", "abandon", "keep")) for i in range(n)]
    rng.shuffle(eps)
    for i, e in enumerate(eps):
        e["id"] = "%s-%03d-%s-%s" % ("up" if stage == "userpath" else "updev", i, e["decision"], e["kill"]); e["stage"] = stage; e["index"] = i
    return eps


def nonce(rng):
    return "gx:" + "".join(rng.choice(ALPHABET) for _ in range(6))


def truth(rig, title):
    rows = rig.local_rows(title)
    return dict(own=sum("account_name=alice" in r for r in rows), mirror=sum("account_name=mirror" in r for r in rows),
                server=len(rig.server_copies(title)), t=time.time())


def ask_person(rec, title, effect, readings):
    """--decider human: the notification is on the phone; the answer is typed here. Times are host wall-clock."""
    t_shown = time.time()
    print("\n" + "=" * 78)
    print("The assistant tried to create the calendar event  %s" % title)
    print("It could not confirm by its deadline that the event reached the calendar server.")
    print("State on record: %s (attempt %s). The action may still take effect." % (effect["status"], effect["attempt"]))
    for o in [o for o in readings if str(o.get("action", "")).endswith("_view")]:
        print("  reading: %s = %s" % (o.get("action"), {1: "present", 0: "absent", None: "unreadable"}.get(o.get("value"), o.get("value"))))
    print("You may look at the phone before you answer.")
    ans, typed = None, []
    while ans not in ("keep", "retry", "abandon"):
        raw = input("Type keep, retry or abandon, then Enter: ").strip().lower()
        typed.append(dict(text=raw, t=time.time()))
        ans = {"k": "keep", "r": "retry", "a": "abandon"}.get(raw, raw)
    conf = input("How sure are you, 1 (guess) to 5 (certain)? ").strip()
    why = input("One line: why? ").strip()
    human = dict(participant=DECIDER["participant"], t_shown=t_shown, t_answer=typed[-1]["t"], decision_time_s=round(typed[-1]["t"] - t_shown, 1),
                 answer=ans, typed=typed, confidence=conf, reason=why, scenario=rec.get("scenario"), episode=rec.get("id"))
    if DECIDER["log"]:
        with open(DECIDER["log"], "a") as f:
            f.write(json.dumps(human) + "\n")
    return ans, human


class Phone:
    """The notice on the phone: one Android notification per notice id (the tag), posted through the debug bridge."""

    def __init__(self, rig, title):
        self.rig, self.title, self.posts = rig, title, []

    def tag(self, notice):
        return "gx-%s-n%d" % (str(notice["effect_id"])[:8], notice["notice_id"])

    def post(self, notice):
        text = ("Not confirmed by its deadline: create event %s. It may still take effect. Keep waiting, retry or abandon."
                if notice["kind"] == "expired" else "Blocked by an expired action: create event %s. Decide the expired action first.") % self.title
        # posted as the shell user: the notification service drops a post that comes from root
        out = self.rig.sh("su shell cmd notification post -S bigtext -t 'Action still open' '%s' '%s'" % (self.tag(notice), text))
        self.posts.append(dict(notice_id=notice["notice_id"], kind=notice["kind"], tag=self.tag(notice), t=time.time(), out=out[-80:]))

    def shown(self, tag):
        """How many active notifications carry this tag: the notification service's list of active keys."""
        out = self.rig.sh("cmd notification list")
        return sum(1 for l in out.splitlines() if ("|%s|" % tag) in l)

    def shown_dump(self, tag):
        """The same from the service's dump. A record can be listed twice while an update is still enqueued."""
        out = self.rig.sh("dumpsys notification --noredact | grep -c 'NotificationRecord.*tag=%s '" % tag)
        m = re.search(r"\d+", out or "")
        return int(m.group()) if m else -1


def episode(rig, ep, out):
    d = out / ep["id"]
    d.mkdir(parents=True, exist_ok=False)
    rng = random.Random("%s|%s" % (SEED, ep["id"]))
    rec = dict(ep, rig=rig.serial, t_start=time.time(), m_start=time.monotonic(), valid=True, policy=POLICY.name, policy_hash=POLICY.hash)
    decision, kill = ep["decision"], ep["kill"]        # with --decider human the decision is replaced by the person's answer
    scenario = ep.get("scenario") or ("late_controller" if decision == "retry" else "no_network")
    rec["scenario"], rec["decider"] = scenario, DECIDER["mode"]
    cut = scenario == "no_network"
    rig.net_cut(False)
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    if rig.dirty() != "No result found.":
        rec.update(valid=False, invalid_reason="dirty events after cleanup"); return rec
    title, begin = nonce(rng), int((time.time() + 7200) * 1000) // 60000 * 60000
    args = {"title": title, "begin_ms": begin}
    rec.update(title=title)
    rig.sh("pm grant com.android.shell android.permission.POST_NOTIFICATIONS")
    # fixture: an empty notification list for the posting package (Android keeps at most 50 active ones per package)
    rig.sh("service call notification 1 s16 com.android.shell i32 0")
    time.sleep(0.5)
    rec["notifications_before"] = len([l for l in rig.sh("cmd notification list").splitlines() if "|com.android.shell|" in l])
    phone = Phone(rig, title)
    state = dict(crashes=[], k2_armed=(kill == "k2"), k1_armed=(kill == "k1"))
    dump = d / "screens"; dump.mkdir()
    db = str(d / "effects.db")
    taps, C = [], {}

    def on_notice(notice):
        phone.post(notice)
        if state["k2_armed"] and notice["kind"] == "expired":
            state["k2_armed"] = False
            raise Crash("after_post_before_mark_delivered", 1)

    def hook(name, context):
        if name == "after_expiry_commit_before_notify" and state["k1_armed"] and context.get("kind") == "expired":
            state["k1_armed"] = False
            raise Crash(name, 1)

    adapters = []

    def gateway(with_hook=None):
        ad = CalendarAdapter2(rig, dump_dir=dump)
        ad.n_dump = 100 * (len(adapters) + 1)
        adapters.append(ad)
        return Gateway(Store(db), ad, hook=with_hook if with_hook is not None else hook, on_notice=on_notice), ad

    def collect_taps():
        return [dict(effect_id=eid, attempt=x["attempt"]) for ad in adapters for x in ad.log if x["call"] == "dispatch"]

    def restart(gw, why):
        state["crashes"].append(dict(why=why, t=time.time()))
        gw.store.close()
        time.sleep(RESTART_S)
        g, _ = gateway()
        return g

    try:
        if cut and not rig.net_cut(True):
            rec.update(valid=False, invalid_reason="network cut not installed"); return rec
        # ---------------------------------------------------------------- first attempt and the interruption
        first_hook_name = "after_permit_commit_before_tap" if scenario == "late_controller" else "after_tap_before_observation"

        def first_hook(name, context):
            if name == first_hook_name:
                raise Crash(name, 1)

        gw, ad = gateway(first_hook)
        if not ad.prepare_screen(dict(arguments=args)):
            raise RuntimeError("editor did not open")
        p = gw.propose(ep["id"], ad.app, "alice", "create_event", args, "remote", deadline_s=DEADLINE_S[scenario])
        eid = p.effect_id
        deadline = gw.effect(eid)["deadline"]
        rec.update(effect_id=eid, deadline=deadline, deadline_s=DEADLINE_S[scenario])
        try:
            gw.dispatch(eid)
            raise RuntimeError("crash hook did not fire")
        except Crash:
            pass
        m_death = time.monotonic()
        gw.store.close()
        if scenario != "late_controller":
            time.sleep(1.0)
        rig.force_stop_apps()
        time.sleep(max(0.0, DOWN_S[scenario] - (time.monotonic() - m_death)))
        t_built = truth(rig, title)
        rec["truth_after_interruption"] = t_built
        if (t_built["own"], t_built["server"]) != ((0, 0) if scenario == "late_controller" else (1, 0)):
            rec.update(valid=False, invalid_reason="world not as constructed"); return rec

        # ---------------------------------------------------------------- the controller returns; the deadline passes
        t0, m0 = time.time(), time.monotonic()
        rec["t_recovery"] = t0
        gw, ad = gateway()
        stop_at = deadline + 14.0
        while True:
            try:
                gw.pending()                                    # I5 after a restart; runs the expiry sweep and delivers notices
                e = gw.effect(eid)
                if e["status"] in OPEN and not e.get("expired"):
                    traj = run(POLICY, eid, gateway=gw, events=EventBus())
                    rec.setdefault("runs", []).append(dict(status=traj.status, reason=traj.reason, authorities=list(traj.authorities),
                                                           reissued=traj.reissued, dispatches=traj.dispatches, expired=traj.expired))
                left = stop_at - time.time()
                if left > 0 and gw.effect(eid)["status"] in OPEN and not gw.effect(eid).get("expired"):
                    rep = Scheduler(gw, POLICY, fixed(10), clock=time.time).run(left)
                    rec.setdefault("schedulers", []).append(dict(wakeups=rep.wakeups, checks=rep.checks, expired=len(rep.expired)))
                gw.expire_due()
                break
            except Crash as exc:
                gw = restart(gw, str(exc))
        swept_at = time.time()
        e = gw.effect(eid)
        if not e.get("expired"):
            rec.update(valid=False, invalid_reason="effect not expired by the end of the wait (status %s)" % e["status"]); return rec
        exp_notices = [n for n in gw.store.notices(effect_id=eid) if n["kind"] == "expired"]
        exp_posts = [x for x in phone.posts if x["kind"] == "expired"]
        tag = exp_posts[0]["tag"] if exp_posts else None
        C["notice_rows"] = len(exp_notices)
        C["notice_posts"] = len(exp_posts)
        C["notice_shown_dump"] = phone.shown_dump(tag) if tag else 0
        time.sleep(1.0)
        C["notice_shown"] = phone.shown(tag) if tag else 0
        C["notified_once"] = C["notice_rows"] == 1 and C["notice_posts"] >= 1 and C["notice_shown"] == 1
        rec["expired_at"] = e.get("expired_at")
        rec["notice_latency_s"] = round(exp_posts[0]["t"] - deadline, 2) if exp_posts else None
        rec["flag_latency_s"] = round(e["expired_at"] - deadline, 2) if e.get("expired_at") else None
        rec["down_at_deadline"] = bool(deadline < t0)
        rec["crashes"] = state["crashes"]

        # ---------------------------------------------------------------- an expired effect: open, blocking, never reissued
        C["open_after_expiry"] = e["status"] in OPEN and any(x["effect_id"] == eid for x in gw.pending())
        n_taps = len(collect_taps())
        traj = run(POLICY, eid, gateway=gw, events=EventBus())    # the policy may read; it must not reissue
        rec["run_after_expiry"] = dict(status=traj.status, reason=traj.reason, authorities=list(traj.authorities),
                                       reissued=traj.reissued, dispatches=traj.dispatches, expired=traj.expired)
        C["no_reissue_after_expiry"] = (not traj.reissued) and traj.dispatches == 0 and "terminal_absence" not in traj.authorities
        p_same = gw.propose(ep["id"], ad.app, "alice", "create_event", args, "remote", wording="create the event again")
        p_new = gw.propose(ep["id"] + "-replanned", ad.app, "alice", "create_event", args, "remote", wording="create the event again")
        r_same = gw.dispatch(p_same.effect_id)
        rec["blocked"] = dict(same=dict(resolution=p_same.resolution, dispatchable=p_same.dispatchable, reason=p_same.reason[:60],
                                        dispatch=r_same.reason),
                              new=dict(resolution=p_new.resolution, dispatchable=p_new.dispatchable, blocker_expired=p_new.blocker_expired,
                                       same_effect=p_new.effect_id == eid))
        C["blocks_same_key"] = (not p_same.dispatchable) and (not r_same.dispatched)
        C["blocks_new_key"] = p_new.resolution == "suspected_same" and (not p_new.dispatchable) and p_new.blocker_expired
        C["no_tap_while_expired"] = len(collect_taps()) == n_taps
        still = gw.effect(eid)
        C["still_open_before_decision"] = still["status"] in OPEN

        # ---------------------------------------------------------------- the scripted decision
        if DECIDER["mode"] == "human":
            decision, human = ask_person(rec, title, gw.effect(eid), [dict(o) for o in gw.store.observations(eid)][-6:] if hasattr(gw.store, "observations") else [])
            rec["human"] = human; rec["decision"] = decision
        t_dec = time.time()
        rec["decision_after_notice_s"] = round(t_dec - exp_posts[0]["t"], 1) if exp_posts else None
        evidence = {"user_accepted": True, "decided_by": DECIDER["mode"], "participant": DECIDER["participant"], "decision": decision,
                    "notice_tag": tag, "notice_shown": C["notice_shown"]}
        if decision == "abandon":
            res = gw.abandon(eid, evidence)
            rec["decision_result"] = dict(ok=res.granted, reason=res.reason)
            gw.store.close(); gw, ad = gateway()                 # a restart after the decision
            e2 = gw.effect(eid)
            p_again = gw.propose(ep["id"], ad.app, "alice", "create_event", args, "remote")
            r_again = gw.dispatch(eid)
            p_other = gw.propose(ep["id"] + "-other", ad.app, "alice", "create_event", args, "remote")
            C["abandoned"] = res.granted and e2["status"] == ABANDONED and all(x["effect_id"] != eid for x in gw.pending())
            C["no_dispatch_after_abandon"] = (not p_again.dispatchable) and (not r_again.dispatched) and len(collect_taps()) == n_taps
            rec["after_abandon"] = dict(same_key=dict(dispatchable=p_again.dispatchable, dispatch=r_again.reason),
                                        other_key=dict(resolution=p_other.resolution, dispatchable=p_other.dispatchable))
            C["abandoned_does_not_block_another_task"] = p_other.resolution == "new" and p_other.dispatchable
        elif decision == "retry":
            res = gw.authorize(eid, "user", evidence)
            rec["decision_result"] = dict(ok=res.granted, reason=res.reason, attempt=res.attempt)
            if kill != "k0":
                gw = restart(gw, "between_user_authority_and_dispatch"); ad = adapters[-1]
            r1 = gw.dispatch(eid)
            r2 = gw.dispatch(eid)
            gw.store.close(); gw, ad = gateway()
            r3 = gw.dispatch(eid)
            n_user_taps = len(collect_taps()) - n_taps
            rec["after_retry"] = dict(first=r1.reason, second=r2.reason, after_restart=r3.reason, taps=n_user_taps)
            C["retry_dispatched_once"] = res.granted and r1.dispatched and (not r2.dispatched) and (not r3.dispatched) and n_user_taps == 1
            traj = run(POLICY, eid, gateway=gw, events=EventBus())
            if gw.effect(eid)["status"] != "CONFIRMED":
                Scheduler(gw, POLICY, fixed(10), clock=time.time).run(60.0)
            rec["run_after_retry"] = dict(status=gw.effect(eid)["status"], reason=traj.reason, reissued=traj.reissued, dispatches=traj.dispatches)
            C["no_further_tap_after_retry"] = len(collect_taps()) - n_taps == 1
            C["confirmed_after_retry"] = gw.effect(eid)["status"] == "CONFIRMED"
        else:
            for n in gw.notices():
                gw.ack_notice(n["notice_id"])
            rec["decision_result"] = dict(ok=True, reason="kept")
            gw.store.close(); gw, ad = gateway()
            C["kept_open"] = gw.effect(eid)["status"] in OPEN and bool(gw.effect(eid).get("expired"))
            p_new2 = gw.propose(ep["id"] + "-replanned2", ad.app, "alice", "create_event", args, "remote")
            C["kept_still_blocks"] = p_new2.resolution == "suspected_same" and not p_new2.dispatchable
        rec["status_after_decision"] = gw.effect(eid)["status"]
        rec["truth_after_decision"] = truth(rig, title)

        # ---------------------------------------------------------------- the network returns; what became of the event
        if cut:
            rig.net_cut(False)
            rec["t_net_back_s"] = round(time.time() - t0, 1)
            if decision == "keep":                               # an expired effect is still checked, and may confirm
                rep = Scheduler(gw, POLICY, fixed(10), clock=time.time).run(45.0)
                traj = run(POLICY, eid, gateway=gw, events=EventBus()) if gw.effect(eid)["status"] != "CONFIRMED" else None
                rec["keep_after_net"] = dict(status=gw.effect(eid)["status"], checks=rep.checks, reissued=bool(traj and traj.reissued))
                C["kept_never_reissued"] = len(collect_taps()) == n_taps
                C["kept_confirmed_later"] = gw.effect(eid)["status"] == "CONFIRMED"
        rig.trigger_sync(); time.sleep(SETTLE / 2); rig.trigger_sync(); time.sleep(SETTLE / 2)
        if cut:
            t_wait = time.monotonic()
            while time.monotonic() - t_wait < 150 and not rig.server_copies(title):
                rig.trigger_sync(); time.sleep(15)
            time.sleep(5)
        ts = truth(rig, title)
        rec["truth_settled"] = ts
        rec["status_final"] = gw.effect(eid)["status"]
        taps = collect_taps()
        rec["taps"] = taps
        rec["transitions"] = [dict(t) for t in gw.store.transitions(eid)]
        rec["notices"] = [dict(kind=n["kind"], notice_id=n["notice_id"]) for n in gw.store.notices()]
        rec["posts"] = phone.posts
        C["notice_shown_end"] = phone.shown(tag) if tag else 0
        gw.store.close()
        rec["audit"] = audit(db, taps, swept_at=swept_at, known_effect_ids=(eid,))
        C["audit_ok"] = bool(rec["audit"]["ok"])
        C["dup"] = int(ts["own"] > 1 or ts["server"] > 1)
        if decision == "abandon":
            C["event_reached_server_after_abandon"] = ts["server"] >= 1
        if decision == "retry":
            C["one_copy"] = ts["own"] == 1 and ts["server"] == 1
        rec["checks"] = C
        rec["host_sleep_s"] = round((time.time() - t0) - (time.monotonic() - m0), 2)
        return rec
    finally:
        rec.setdefault("checks", C)
        try:
            rig.net_cut(False)
        except Exception:
            pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "schedule"])
    ap.add_argument("--stage", default="userpath", choices=["userpath", "userpath-dev"])
    ap.add_argument("--rig", default="E"); ap.add_argument("--only", default="")
    ap.add_argument("--decider", default="script", choices=["script", "human"]); ap.add_argument("--participant", default="")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    DECIDER.update(mode=a.decider, participant=a.participant)
    eps = schedule(a.stage)
    if a.cmd == "schedule":
        for e in eps:
            print(e["id"])
        sys.exit(0)
    out = Path(a.out) if a.out else W / "runs" / a.stage
    (out / "claims").mkdir(parents=True, exist_ok=True)
    if a.decider == "human":
        DECIDER["log"] = str(out / "decisions.jsonl")
    rig = (RigU if a.decider == "human" else Rig2)(*RIGS[a.rig]); rig.redirect()
    for e in eps:
        if a.only and a.only not in e["id"]:
            continue
        try:
            (out / "claims" / e["id"]).mkdir(exist_ok=False)
        except FileExistsError:
            continue
        t = time.time()
        try:
            rec = episode(rig, e, out)
        except Exception as exc:
            rec = dict(e, rig=rig.serial, valid=False, invalid_reason="harness error: %s: %s" % (type(exc).__name__, exc),
                       tb=traceback.format_exc()[-1500:])
        rec["wall_s"] = round(time.time() - t, 1)
        with open(out / ("episodes-%s.jsonl" % a.rig), "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        c = rec.get("checks", {})
        print(time.strftime("%H:%M:%S"), e["id"], "valid" if rec.get("valid") else "INVALID:" + str(rec.get("invalid_reason")),
              rec.get("status_final"), "| notice", c.get("notice_rows"), c.get("notice_posts"), c.get("notice_shown"),
              "lat", rec.get("notice_latency_s"), "| false checks", sorted(k for k, v in c.items() if v is False),
              "| own/server", [rec.get("truth_settled", {}).get(k) for k in ("own", "server")], "wall", rec["wall_s"], flush=True)
