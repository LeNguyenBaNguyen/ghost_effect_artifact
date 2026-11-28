"""Version 2: ABANDONED, expiry, the lifecycle rule for identity, the schema migration."""
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest

from _util import ARGS, Rig, RigCase

from gx import (ABANDONED, CONFIRMED, FINAL_STATES, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED,
                Backoff, Crash, EvidenceError, IllegalTransition, PermitError, Scheduler, Store, StoreError, event_driven,
                migrate_v1, raise_at)
from gx.audit import audit
from gx.store import ALL_STATES, EFFECT_TRANSITIONS, OPEN_STATES, TRANSITIONS, ExpiredError

USER = {"user_accepted": True, "by": "test"}


class Base(RigCase):
    def drive(self, r, state, goal="local", **kw):
        p = r.propose(task="t-%s-%d" % (state, len(r.store.effects())), goal=goal,
                      args={"title": "x %s %d" % (state, len(r.store.effects()))}, **kw)
        eid, s = p.effect_id, r.store
        if state == PREPARED:
            return eid
        if state == ABANDONED:
            s.abandon(eid, USER)
            return eid
        s.consume_permit(eid)
        if state == PENDING:
            s.authorize_native_resume(eid, {"native_pending": True})
        elif state == UNRESOLVED:
            s.set_status(eid, UNRESOLVED, "test")
        elif state == REISSUE_AUTHORIZED:
            s.authorize_new_attempt(eid, "user", USER)
        elif state == CONFIRMED:
            s.set_status(eid, CONFIRMED, "test", self.positive(r, eid, goal))
        return eid

    def positive(self, r, eid, goal="local"):
        return r.store.record_observation(eid, action="search_view", effect_class="expose", origin=goal, value=1,
                                          captured_at=r.world.now(), bears_on=(goal,))

    def ok(self, r, **kw):
        report = audit(r.path, r.world.taps(), shared_clock=True, **kw)
        self.assertTrue(report["ok"], report["violations"])
        return report


class ExtendedMachineTest(Base):
    def test_the_extended_machine_adds_only_abandoned(self):
        self.assertEqual(set(ALL_STATES) - set(EFFECT_TRANSITIONS), {ABANDONED})
        for state in ALL_STATES:
            want = set(EFFECT_TRANSITIONS.get(state, ())) | ({ABANDONED} if state in OPEN_STATES else set())
            self.assertEqual(set(TRANSITIONS[state]), want, state)
        self.assertEqual(set(FINAL_STATES), {s for s in ALL_STATES if not TRANSITIONS[s]})

    def attempt(self, r, eid, to):
        s = r.store
        if to == MAY_HAVE_DISPATCHED:
            s.consume_permit(eid)
        elif to == REISSUE_AUTHORIZED:
            s.authorize_new_attempt(eid, "user", USER)
        elif to == CONFIRMED:
            s.set_status(eid, CONFIRMED, "t", self.positive(r, eid))
        elif to == ABANDONED:
            s.abandon(eid, USER)
        elif to == PREPARED:
            raise IllegalTransition("nothing leads back to PREPARED")
        else:
            s.set_status(eid, to, "t")

    def test_every_pair_of_the_seven_states(self):
        r = self.rig()
        checked = 0
        for src in ALL_STATES:
            for dst in ALL_STATES:
                if src == dst or (src, dst) == (PENDING, REISSUE_AUTHORIZED):     # the documented two-step, tested in test_store
                    continue
                eid = self.drive(r, src)
                if dst in TRANSITIONS[src]:
                    self.attempt(r, eid, dst)
                    self.assertEqual(r.store.get_effect(eid)["status"], dst, (src, dst))
                else:
                    with self.assertRaises((IllegalTransition, PermitError), msg=(src, dst)):
                        self.attempt(r, eid, dst)
                    self.assertEqual(r.store.get_effect(eid)["status"], src, (src, dst))
                checked += 1
        self.assertEqual(checked, 41)
        self.ok(r)

    def test_a_final_state_cannot_be_left_even_by_raw_sql(self):
        r = self.rig()
        for state in FINAL_STATES:
            eid = self.drive(r, state)
            with self.assertRaises(Exception):
                r.store.db.execute("UPDATE effects SET status='UNRESOLVED' WHERE logical_id=?", (eid,))


class AbandonTest(Base):
    def test_abandon_needs_the_user_and_records_the_evidence(self):
        r = self.rig("not_applied")
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        for bad in ({}, {"user_accepted": "yes"}, {"user_accepted": False}, {"note": "the agent thinks so"}):
            self.assertEqual(r.gw.abandon(p.effect_id, bad).reason, "refused:user_acceptance_missing")
        self.assertEqual(r.gw.effect(p.effect_id)["status"], MAY_HAVE_DISPATCHED)
        res = r.gw.abandon(p.effect_id, dict(USER, note="never mind"))
        self.assertTrue(res.granted)
        row = r.store.authorities(p.effect_id, authority="user")[0]
        self.assertEqual((row["decision"], row["new_attempt_no"], row["evidence"]["note"], row["evidence"]["status_when_abandoned"],
                          row["evidence"]["may_have_dispatched"]), ("abandon", None, "never mind", MAY_HAVE_DISPATCHED, True))
        self.assertEqual(r.store.transitions(p.effect_id)[-1]["authority_id"], row["authority_id"])
        self.assertEqual(r.gw.abandon(p.effect_id, USER).reason, "refused:status_abandoned")
        self.ok(r)

    def test_abandoned_is_not_pending_and_never_dispatches(self):
        for state in OPEN_STATES:
            r = self.rig("not_applied")
            eid = self.drive(r, state, goal="remote")
            taps = len(r.world.taps())
            self.assertTrue(r.gw.abandon(eid, USER).granted, state)
            r.restart()
            self.assertNotIn(eid, [e["effect_id"] for e in r.gw.pending()], state)
            self.assertEqual(r.gw.dispatch(eid).reason, "refused:status_abandoned", state)
            self.assertFalse(r.gw.authorize(eid, "user", USER).granted, state)
            self.assertFalse(r.gw.authorize(eid, "native_resume", {"native_pending": True}).granted, state)
            self.assertEqual(r.run(r.policy(), eid).reason, "abandoned_by_user")
            self.assertEqual(len(r.world.taps()), taps, state)
            self.assertEqual([a["status"] for a in r.store.attempts(eid)][-1], ABANDONED)
            states = [x[0] for x in r.store.db.execute("SELECT state FROM permits WHERE logical_id=?", (eid,))]
            self.assertNotIn("unconsumed", states, state)
            self.assertEqual("revoked" in states, state in (PREPARED, REISSUE_AUTHORIZED), state)
            self.assertEqual(r.store.obligations("open"), [])
            self.ok(r)

    def test_a_revoked_permit_is_final(self):
        r = self.rig()
        eid = self.drive(r, PREPARED)
        r.store.abandon(eid, USER)
        with self.assertRaises(Exception):
            r.store.db.execute("UPDATE permits SET state='unconsumed' WHERE logical_id=?", (eid,))

    def test_kill_inside_abandon_leaves_the_effect_open(self):
        r = self.rig("not_applied", hook=raise_at("before_status_commit"))
        p = r.propose()
        with self.assertRaises(Crash):
            r.gw.abandon(p.effect_id, USER)
        r.restart()
        self.assertEqual(r.gw.effect(p.effect_id)["status"], PREPARED)
        self.assertEqual(r.store.authorities(p.effect_id), [])
        self.assertTrue(r.gw.dispatch(p.effect_id).dispatched)
        self.ok(r)


class ExpiryTest(Base):
    def test_expiry_flags_notifies_once_and_keeps_the_effect_open(self):
        got = []
        r = self.rig("not_applied", gateway_kw={"on_notice": got.append})
        p = r.propose(deadline_s=30)
        r.gw.dispatch(p.effect_id)
        self.assertEqual(r.gw.expire_due(), [])
        r.world.sleep(29.0)
        self.assertEqual(r.gw.expire_due(), [])
        r.world.sleep(1.0)
        self.assertEqual(r.gw.expire_due(), [p.effect_id])
        self.assertEqual(r.gw.expire_due(), [])
        e = r.gw.effect(p.effect_id)
        self.assertEqual((e["expired"], e["status"], e["expired_at"]), (True, MAY_HAVE_DISPATCHED, r.world.now()))
        self.assertGreaterEqual(e["expired_at"], e["deadline"])
        self.assertEqual([(n["kind"], n["effect_id"]) for n in got], [("expired", p.effect_id)])
        r.restart()
        self.assertEqual([x["effect_id"] for x in r.gw.pending()], [p.effect_id])
        self.assertEqual(len(r.gw.notices()), 1)
        r.gw.ack_notice(r.gw.notices()[0]["notice_id"])
        self.assertEqual(r.gw.notices(), [])
        self.ok(r, swept_at=r.world.now())

    def test_the_runtime_never_reissues_or_dispatches_past_the_deadline(self):
        r = self.rig("not_applied")
        late = r.propose("late", deadline_s=5)                    # PREPARED when the deadline passes
        p = r.propose("t1", args={"title": "other"}, deadline_s=5)
        r.gw.dispatch(p.effect_id)
        policy = r.policy()
        traj = r.run(policy, p.effect_id)                         # the waits (15 s) outlast the deadline
        self.assertEqual((traj.status, traj.reissued, traj.expired), (UNRESOLVED, False, True))
        self.assertIn("expired", traj.reason)
        ids = [o["obs_id"] for o in r.store.observations(p.effect_id, readings_only=True) if o["value"] == 0][-4:]
        res = r.gw.authorize(p.effect_id, "terminal_absence", {"policy_hash": policy.hash, "observation_ids": ids})
        self.assertEqual(res.reason, "refused:expired")
        with self.assertRaises(ExpiredError):
            r.store.authorize_new_attempt(p.effect_id, "terminal_absence", {"observation_ids": ids}, policy.hash)
        self.assertEqual(r.gw.dispatch(late.effect_id).reason, "refused:expired")
        again = r.propose("late")
        self.assertEqual((again.dispatchable, again.expired), (False, True))
        self.assertEqual(len(r.world.taps()), 1)
        self.ok(r, swept_at=r.world.now())

    def test_only_a_user_authority_given_after_the_expiry_can_dispatch(self):
        r = self.rig("not_applied")
        before = self.drive(r, UNRESOLVED, goal="remote", deadline_s=50)
        after = self.drive(r, UNRESOLVED, goal="remote", deadline_s=50)
        self.assertTrue(r.gw.authorize(before, "user", USER).granted)      # accepted before the deadline, not yet dispatched
        r.world.sleep(60.0)
        self.assertEqual(r.gw.dispatch(before).reason, "refused:expired")
        self.assertTrue(r.gw.authorize(after, "user", USER).granted)       # the user answers the expiry notice
        self.assertTrue(r.gw.dispatch(after).dispatched)
        self.assertTrue(r.gw.abandon(before, USER).granted)
        self.ok(r, swept_at=r.world.now())

    def test_a_notice_is_delivered_again_after_a_kill_before_the_callback(self):
        got = []
        r = self.rig("not_applied", hook=raise_at("after_expiry_commit_before_notify"), gateway_kw={"on_notice": got.append})
        p = r.propose(deadline_s=1)
        r.world.sleep(2.0)
        with self.assertRaises(Crash):
            r.gw.expire_due()
        self.assertEqual(got, [])
        r.restart()
        self.assertTrue(r.gw.effect(p.effect_id)["expired"])
        r.gw.pending()
        r.gw.pending()
        self.assertEqual(len(got), 1)                             # at least once, and not again once marked delivered
        self.assertEqual(len(r.store.notices(kind="expired")), 1)
        self.ok(r, swept_at=r.world.now())

    def test_the_scheduler_flags_at_the_deadline_and_keeps_serving_the_effect(self):
        got = []
        r = self.rig("applies_late", late_delay_s=40.0, gateway_kw={"on_notice": got.append})
        p = r.propose(deadline_s=12)
        r.gw.dispatch(p.effect_id)
        r.gw.settle(p.effect_id, UNRESOLVED, "test")
        s = Scheduler(r.gw, r.policy(), event_driven(("sync_finished",), Backoff(50, 2, 60)), clock=r.world.now,
                      sleep=r.world.sleep, events=r.bus)
        report = s.run(120)
        self.assertEqual(report.expired, [p.effect_id])
        self.assertEqual(len(got), 1)
        e = r.gw.effect(p.effect_id)
        self.assertEqual((e["status"], e["expired"]), (CONFIRMED, True))     # confirmed by observation after it expired
        self.assertEqual(e["expired_at"], e["deadline"])                     # the scheduler woke up for the deadline, not for a check
        self.assertEqual(len(r.world.taps()), 1)
        self.ok(r, swept_at=r.world.now())

    def test_a_default_deadline_and_no_deadline(self):
        r = self.rig(gateway_kw={"default_deadline_s": 10})
        a, b = r.propose("a"), r.propose("b", args={"title": "b"}, deadline_s=99)
        self.assertEqual((r.gw.effect(a.effect_id)["deadline"], r.gw.effect(b.effect_id)["deadline"]),
                         (r.world.now() + 10, r.world.now() + 99))
        r2 = self.rig()
        c = r2.propose("c")
        self.assertIsNone(r2.gw.effect(c.effect_id)["deadline"])
        r2.world.sleep(1e6)
        self.assertEqual(r2.gw.expire_due(), [])
        with self.assertRaises(Exception):                         # the deadline is fixed at preparation
            r.store.db.execute("UPDATE effects SET deadline=deadline+1000")


class IdentityLifecycleTest(Base):
    def test_an_abandoned_effect_blocks_its_own_task_and_nothing_else(self):
        r = self.rig("not_applied")
        a = r.propose("A")
        r.gw.dispatch(a.effect_id)
        self.assertEqual(r.propose("B").resolution, "suspected_same")
        r.gw.abandon(a.effect_id, USER)
        same = r.propose("A")
        self.assertEqual((same.resolution, same.effect_id, same.dispatchable, same.reason),
                         ("same_effect", a.effect_id, False, "same_effect_is_ABANDONED"))
        other = r.propose("C")
        self.assertEqual((other.resolution, other.dispatchable), ("new", True))

    def test_an_expired_effect_that_was_never_sent_does_not_block(self):
        r = self.rig("not_applied")
        a = r.propose("A", deadline_s=5)
        self.assertEqual(r.propose("B").resolution, "suspected_same")          # before the deadline it does
        r.world.sleep(10.0)
        c = r.propose("C")
        self.assertEqual((c.resolution, c.dispatchable), ("new", True))
        self.assertTrue(r.gw.effect(a.effect_id)["expired"])
        self.ok(r, swept_at=r.world.now())

    def test_an_expired_effect_that_may_have_dispatched_holds_until_the_user_decides(self):
        r = self.rig("not_applied")
        a = r.propose("A", deadline_s=5)
        r.gw.dispatch(a.effect_id)
        r.world.sleep(10.0)
        b = r.propose("B")
        self.assertEqual((b.resolution, b.dispatchable, b.blocker_expired), ("suspected_same", False, True))
        self.assertIn("expired", b.reason)
        kinds = [n["kind"] for n in r.gw.notices()]
        self.assertEqual(sorted(kinds), ["blocked_by_expired", "expired"])
        self.assertFalse(r.gw.dispatch(b.effect_id).dispatched)
        split = r.gw.authorize_distinct(b, USER)                               # one way out
        self.assertTrue(r.gw.dispatch(split.effect_id).dispatched)
        r.gw.abandon(a.effect_id, USER)                                        # the other
        r.gw.abandon(split.effect_id, USER)
        self.assertEqual(r.propose("C").resolution, "new")
        self.ok(r, swept_at=r.world.now())

    def test_release_mode_lets_the_identical_proposal_through(self):
        r = self.rig("not_applied", gateway_kw={"rule2_expired": "release"})
        a = r.propose("A", deadline_s=5)
        r.gw.dispatch(a.effect_id)
        r.world.sleep(10.0)
        b = r.propose("B")
        self.assertEqual((b.resolution, b.dispatchable), ("new", True))
        with self.assertRaises(ValueError):
            r.store.propose(task_key="x", app="simapp", account="a", operation="o", slot=0, arguments_norm="{}",
                            arguments_raw="{}", wording=None, goal_scope="local", contract_version="1", rule2_expired="maybe")

    def test_identity_eval_lifecycle_categories(self):
        import identity_eval
        res = identity_eval.evaluate(n_per_category=6)
        hold = res["arms"]["rules1+2_default_normaliser"]["per_category"]
        release = res["arms"]["rules1+2_default_normaliser_expired_release"]["per_category"]
        wrong = lambda c: c["wrong_split"] + c["wrong_merge"]
        self.assertEqual([wrong(hold[c]) for c in ("replan_same_key_after_abandoned", "distinct_new_key_identical_after_abandoned",
                                                   "replan_new_key_after_expired", "new_key_identical_after_expired_unsent")], [0, 0, 0, 0])
        self.assertEqual([wrong(hold[c]) for c in ("replan_new_key_after_abandoned", "distinct_new_key_identical_after_expired")], [6, 6])
        self.assertEqual((wrong(release["replan_new_key_after_expired"]), wrong(release["distinct_new_key_identical_after_expired"])), (6, 0))
        exits = res["exits_from_expired_block"]
        self.assertEqual((exits["refused"], exits["notice_queued_for_user"], exits["exit_authorize_distinct_gives_dispatchable_effect"],
                          exits["exit_abandon_then_proposal_is_new"]), (6, 6, 6, 6))


class StoreOptionsTest(Base):
    def test_synchronous_argument(self):
        d = tempfile.mkdtemp(prefix="gx-sync-")
        self.addCleanup(shutil.rmtree, d, True)
        for mode, value in (("FULL", 2), ("NORMAL", 1), ("OFF", 0)):
            s = Store(os.path.join(d, mode + ".db"), synchronous=mode)
            self.assertEqual(s.pragmas()["synchronous"], value)
            s.close()
        with self.assertRaises(ValueError):
            Store(os.path.join(d, "x.db"), synchronous="sometimes")

    def test_a_store_of_runtime_v1_is_refused_then_migrated(self):
        v1_root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "runtime")
        if not os.path.exists(os.path.join(v1_root, "gx", "__init__.py")):
            self.skipTest("the frozen runtime/ folder is not next to runtime-v2/")
        spec = importlib.util.spec_from_file_location("gx_v1", os.path.join(v1_root, "gx", "__init__.py"),
                                                      submodule_search_locations=[os.path.join(v1_root, "gx")])
        v1 = importlib.util.module_from_spec(spec)
        sys.modules["gx_v1"] = v1
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules) if k == "gx_v1" or k.startswith("gx_v1.")])
        write_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True     # runtime/ is frozen: write nothing into it
        try:
            spec.loader.exec_module(v1)
        finally:
            sys.dont_write_bytecode = write_bytecode
        r = self.rig("not_applied")
        path = os.path.join(r.dir, "v1.db")
        old = v1.Store(path, clock=r.world.now)
        gw = v1.Gateway(old, r.adapter)
        a = gw.propose("t1", "simapp", "acct", "create_event", dict(ARGS), "remote")
        gw.dispatch(a.effect_id)
        b = gw.propose("t2", "simapp", "acct", "create_event", {"title": "second"}, "remote")
        gw.dispatch(b.effect_id)
        gw.authorize(b.effect_id, "user", USER)
        old.close()
        with self.assertRaises(StoreError) as ctx:
            Store(path)
        self.assertIn("migrate=True", str(ctx.exception))
        self.assertTrue(migrate_v1(path))
        self.assertFalse(migrate_v1(path))
        new = Store(path, clock=r.world.now, migrate=True)
        self.addCleanup(new.close)
        self.assertEqual({e["status"] for e in new.pending()}, {MAY_HAVE_DISPATCHED, REISSUE_AUTHORIZED})
        self.assertEqual(new.authorities(b.effect_id)[0]["decision"], "attempt")
        new.abandon(b.effect_id, USER)                                   # the widened CHECK lists accept the new values
        self.assertEqual(new.get_effect(b.effect_id)["status"], ABANDONED)
        with self.assertRaises(Exception):
            new.db.execute("UPDATE effects SET status='NONSENSE' WHERE logical_id=?", (a.effect_id,))
        report = audit(path, r.world.taps())
        self.assertTrue(report["ok"], report["violations"])
        with self.assertRaises(Exception):                               # and the v1 runtime now refuses it
            v1.Store(path)


if __name__ == "__main__":
    unittest.main()
