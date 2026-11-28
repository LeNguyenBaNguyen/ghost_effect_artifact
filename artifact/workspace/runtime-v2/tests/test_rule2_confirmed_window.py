"""Rule 2c (`Gateway(rule2_confirmed_window_s=W)`): an identical proposal under another task key is suspected-same
while an identical effect that was dispatched has been CONFIRMED for at most W seconds (store clock)."""
import unittest

import _util
from _util import ARGS, RigCase
from gx import CONFIRMED, PREPARED, ABANDONED
from gx.audit import audit
from gx.store import EvidenceError

USER = {"user_accepted": True, "by": "test"}
W = 600.0


class ConfirmedWindowTest(RigCase):
    def confirmed(self, window=W, mode="clean", task="t1", args=None):
        """A rig with one effect proposed, dispatched and CONFIRMED by the policy. Returns (rig, proposal)."""
        r = self.rig(mode, gateway_kw={} if window is None else {"rule2_confirmed_window_s": window})
        p = r.propose(task, args=args)
        self.assertTrue(r.gw.dispatch(p.effect_id).dispatched)
        r.run(r.policy(), p.effect_id)
        self.assertEqual(r.gw.effect(p.effect_id)["status"], CONFIRMED)
        return r, p

    def confirmed_at(self, r, effect_id):
        return r.store.db.execute("SELECT MAX(t) FROM transitions WHERE logical_id=? AND to_status='CONFIRMED'",
                                  (effect_id,)).fetchone()[0]

    # ---- off: the old behaviour, unchanged
    def test_off_by_default_a_new_key_after_confirmation_is_a_new_effect(self):
        r, p = self.confirmed(window=None)
        q = r.propose("t2")
        self.assertEqual((q.resolution, q.rule, q.dispatchable), ("new", 3, True))
        self.assertIsNone(q.blocker_confirmed_recently)
        self.assertNotEqual(q.effect_id, p.effect_id)

    # ---- on, inside the window
    def test_inside_the_window_the_proposal_is_suspected_same_and_refused(self):
        r, p = self.confirmed()
        r.world.sleep(30)
        taps = len(r.world.taps())
        q = r.propose("t2")
        self.assertEqual((q.resolution, q.rule, q.dispatchable), ("suspected_same", 2, False))
        self.assertEqual(q.effect_id, p.effect_id)                 # the existing handle
        self.assertEqual(q.candidates, (p.effect_id,))
        self.assertAlmostEqual(q.blocker_confirmed_recently, r.world.now() - self.confirmed_at(r, p.effect_id), places=6)
        self.assertGreaterEqual(q.blocker_confirmed_recently, 30)
        self.assertIn("suspected_same_effect_confirmed_recently", q.reason)
        self.assertFalse(q.blocker_expired)
        d = r.gw.dispatch(q.effect_id)                             # the handle is the confirmed effect: no permit
        self.assertFalse(d.dispatched)
        self.assertEqual(len(r.world.taps()), taps)
        self.assertEqual(len(r.gw.pending()), 0)                   # nothing new was created
        row = r.store.db.execute("SELECT resolution, rule, logical_id FROM proposals WHERE proposal_id=?", (q.proposal_id,)).fetchone()
        self.assertEqual(tuple(row), ("suspected_same", 2, p.effect_id))   # the refusal is on record
        self.assertTrue(audit(r.path, r.world.taps())["ok"])

    def test_normalised_content_decides_not_the_raw_text(self):
        r, p = self.confirmed()
        q = r.propose("t2", args={"title": "  lunch with   BOB ", "when": ARGS["when"]})
        self.assertEqual(q.resolution, "suspected_same")
        z = r.propose("t3", args={"title": "Lunch with Bob", "when": "2026-11-27 12:00"})     # different arguments
        self.assertEqual((z.resolution, z.dispatchable), ("new", True))
        self.assertIsNone(z.blocker_confirmed_recently)

    def test_rule_1_is_unchanged(self):
        r, p = self.confirmed()
        q = r.propose("t1")
        self.assertEqual((q.resolution, q.rule, q.dispatchable, q.effect_id), ("same_effect", 1, False, p.effect_id))
        self.assertIsNone(q.blocker_confirmed_recently)

    # ---- the boundary and the other direction
    def test_boundary_of_the_window(self):
        r, p = self.confirmed(window=100.0)
        t_conf = self.confirmed_at(r, p.effect_id)
        r.world.sleep(t_conf + 100.0 - r.world.now())              # exactly W after the confirmation: still inside
        self.assertAlmostEqual(r.world.now() - t_conf, 100.0, places=6)
        q = r.propose("t2")
        self.assertEqual(q.resolution, "suspected_same")
        self.assertAlmostEqual(q.blocker_confirmed_recently, 100.0, places=6)
        r.world.sleep(0.001)                                       # just after: outside
        z = r.propose("t3")
        self.assertEqual((z.resolution, z.dispatchable), ("new", True))
        self.assertIsNone(z.blocker_confirmed_recently)

    def test_after_the_window_a_new_key_is_a_new_effect(self):
        r, p = self.confirmed()
        r.world.sleep(W + 1)
        q = r.propose("t2")
        self.assertEqual((q.resolution, q.rule, q.dispatchable), ("new", 3, True))
        self.assertTrue(r.gw.dispatch(q.effect_id).dispatched)
        self.assertTrue(audit(r.path, r.world.taps())["ok"])

    def test_the_window_runs_from_the_confirmation_not_from_the_dispatch(self):
        r = self.rig("clean", gateway_kw={"rule2_confirmed_window_s": 50.0})
        p = r.propose("t1")
        r.gw.dispatch(p.effect_id)
        r.world.sleep(200)                                         # confirmed long after the tap
        r.run(r.policy(), p.effect_id)
        self.assertEqual(r.gw.effect(p.effect_id)["status"], CONFIRMED)
        r.world.sleep(20)
        self.assertEqual(r.propose("t2").resolution, "suspected_same")

    def test_zero_and_invalid_windows(self):
        r, p = self.confirmed(window=0.0)
        r.world.sleep(0.5)
        self.assertEqual(r.propose("t2").resolution, "new")
        from gx import Gateway
        with self.assertRaises(ValueError):
            Gateway(r.store, r.adapter, rule2_confirmed_window_s=-1)

    # ---- what does not block
    def test_an_abandoned_effect_never_blocks(self):
        r = self.rig("clean", gateway_kw={"rule2_confirmed_window_s": W})
        p = r.propose("t1")
        r.gw.dispatch(p.effect_id)                                 # dispatched, then abandoned by the user
        self.assertTrue(r.gw.abandon(p.effect_id, USER).granted)
        self.assertEqual(r.gw.effect(p.effect_id)["status"], ABANDONED)
        q = r.propose("t2")
        self.assertEqual((q.resolution, q.dispatchable), ("new", True))
        self.assertIsNone(q.blocker_confirmed_recently)

    def test_an_effect_that_was_never_dispatched_blocks_only_as_before(self):
        r = self.rig("clean", gateway_kw={"rule2_confirmed_window_s": W})
        p = r.propose("t1")                                        # PREPARED, permit unconsumed: the old rule 2, not 2c
        q = r.propose("t2")
        self.assertEqual(q.resolution, "suspected_same")
        self.assertIsNone(q.blocker_confirmed_recently)
        r.gw.abandon(p.effect_id, USER)                            # never sent, abandoned: no block of either kind
        z = r.propose("t3")
        self.assertEqual((z.resolution, z.dispatchable), ("new", True))

    def test_the_consumed_permit_clause(self):
        # Through the API a CONFIRMED effect always has a consumed permit. To check the clause itself, a store is
        # forged: the trigger that makes `consumed` final is dropped and the permit is set back to unconsumed.
        import sqlite3
        r, p = self.confirmed()
        self.assertEqual(r.propose("t2").resolution, "suspected_same")
        raw = sqlite3.connect(r.path)
        raw.execute("DROP TRIGGER permits_consumed_final")
        raw.execute("UPDATE permits SET state='unconsumed', consumed_at=NULL WHERE logical_id=?", (p.effect_id,))
        raw.commit(); raw.close()
        q = r.propose("t3")
        self.assertEqual((q.resolution, q.dispatchable), ("new", True))
        self.assertIsNone(q.blocker_confirmed_recently)

    # ---- the user authority separates the pair
    def test_only_the_user_authority_separates_them(self):
        r, p = self.confirmed()
        q = r.propose("t2")
        self.assertEqual(q.resolution, "suspected_same")
        with self.assertRaises(EvidenceError):
            r.gw.authorize_distinct(q, {"user_accepted": False})
        self.assertEqual(len(r.gw.pending()), 0)
        d = r.gw.authorize_distinct(q, USER)
        self.assertEqual((d.resolution, d.dispatchable), ("user_distinct", True))
        self.assertNotEqual(d.effect_id, p.effect_id)
        self.assertEqual(r.gw.effect(d.effect_id)["status"], PREPARED)
        self.assertEqual(r.gw.effect(d.effect_id)["task_key"], "t2")
        self.assertTrue(r.gw.dispatch(d.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 2)
        ev = r.store.authorities(d.effect_id)
        self.assertEqual((ev[0]["authority"], ev[0]["decision"]), ("user", "distinct"))
        self.assertEqual(ev[0]["evidence"]["suspected_same_as"], p.effect_id)
        again = r.propose("t2")                                    # the separated task is now its own effect (rule 1)
        self.assertEqual((again.resolution, again.effect_id), ("same_effect", d.effect_id))
        self.assertTrue(audit(r.path, r.world.taps())["ok"])

    def test_the_handle_is_the_most_recently_confirmed_effect(self):
        r, p = self.confirmed()
        d = r.gw.authorize_distinct(r.propose("t2"), USER)
        r.gw.dispatch(d.effect_id)
        r.world.sleep(40)
        r.run(r.policy(), d.effect_id)
        self.assertEqual(r.gw.effect(d.effect_id)["status"], CONFIRMED)
        q = r.propose("t3")
        self.assertEqual(q.resolution, "suspected_same")
        self.assertEqual(q.effect_id, d.effect_id)
        self.assertEqual(set(q.candidates), {p.effect_id, d.effect_id})
        self.assertEqual(q.candidates[0], d.effect_id)

    def test_an_open_identical_effect_takes_precedence_over_the_window(self):
        r, p = self.confirmed()
        d = r.gw.authorize_distinct(r.propose("t2"), USER)         # open (PREPARED) identical effect
        q = r.propose("t3")
        self.assertEqual((q.resolution, q.effect_id), ("suspected_same", d.effect_id))
        self.assertIsNone(q.blocker_confirmed_recently)            # the old rule 2 answered

    # ---- restart
    def test_the_window_survives_a_restart_because_it_is_read_from_the_store(self):
        r, p = self.confirmed()
        r.world.sleep(10)
        r.restart()
        q = r.propose("t2")
        self.assertEqual((q.resolution, q.effect_id), ("suspected_same", p.effect_id))
        self.assertGreaterEqual(q.blocker_confirmed_recently, 10)
        r.world.sleep(W)
        r.restart()
        self.assertEqual(r.propose("t3").resolution, "new")

    def test_the_option_is_configuration_a_gateway_restarted_without_it_does_not_apply_it(self):
        r, p = self.confirmed()
        r.gateway_kw = {}
        r.restart()
        self.assertEqual(r.propose("t2").resolution, "new")

    def test_a_confirmation_stamped_in_the_future_of_the_clock_counts_as_inside(self):
        r, p = self.confirmed(window=10.0)
        t_conf = self.confirmed_at(r, p.effect_id)
        r.store.clock = lambda: t_conf - 5.0                       # the clock was stepped back
        q = r.propose("t2")
        self.assertEqual(q.resolution, "suspected_same")
        self.assertEqual(q.blocker_confirmed_recently, 0.0)

    def test_reply_lost_then_confirmed_by_native_resume_blocks_too(self):
        r = self.rig("applied_reply_lost", gateway_kw={"rule2_confirmed_window_s": W})
        p = r.propose("t1")
        r.gw.dispatch(p.effect_id)
        r.restart()
        for e in r.gw.pending():
            r.run(r.policy(), e["effect_id"])
        self.assertEqual(r.gw.effect(p.effect_id)["status"], CONFIRMED)
        q = r.propose("t1-restart")
        self.assertEqual((q.resolution, q.dispatchable, q.effect_id), ("suspected_same", False, p.effect_id))
        self.assertEqual(len(r.world.taps()), 1)
        self.assertEqual(r.world.instances("remote", r.gw.effect(p.effect_id)["arguments_normalised"]), 1)


if __name__ == "__main__":
    unittest.main()
