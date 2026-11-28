import threading
import unittest

from _util import ARGS, RigCase

from gx import (CONFIRMED, HOOKS, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED,
                ActionNotAllowed, Adapter, Crash, Gateway, Store, certify, raise_at)
from gx.simapp import SimAdapter

USER = {"user_accepted": True, "by": "test"}


class IdentityTest(RigCase):
    def test_rule_3_new_effect(self):
        r = self.rig()
        p = r.propose()
        self.assertEqual((p.resolution, p.rule, p.dispatchable, p.status), ("new", 3, True, PREPARED))
        a = r.store.attempts(p.effect_id)
        self.assertEqual([(x["attempt_no"], x["authority"], x["status"]) for x in a], [(1, "first", PREPARED)])
        self.assertEqual(r.store.permit(a[0]["permit_id"])["state"], "unconsumed")

    def test_rule_1_same_task_and_slot_whatever_the_wording(self):
        r = self.rig()
        p = r.propose(goal="remote")
        r.gw.dispatch(p.effect_id)
        q = r.propose(args={"title": "a completely different sentence", "when": "next week"}, goal="local",
                      wording="replanned")
        self.assertEqual((q.resolution, q.rule, q.effect_id, q.dispatchable), ("same_effect", 1, p.effect_id, False))
        e = r.gw.effect(p.effect_id)
        self.assertEqual((e["goal_scope"], e["arguments"]), ("remote", ARGS))        # I4: recorded goal and arguments stay
        self.assertEqual(len(r.store.effects()), 1)
        # another slot of the same task: a new effect when the content differs ...
        self.assertEqual(r.propose(slot=1, args={"title": "Dinner with Ann", "when": "2026-11-27"}).resolution, "new")
        # ... and suspected-same when it repeats the content of an unresolved effect (rule 2 is not limited
        # to other task keys here; see API.md, deviations)
        self.assertEqual(r.propose(slot=2).resolution, "suspected_same")

    def test_rule_1_before_dispatch_keeps_the_single_permit(self):
        r = self.rig()
        p = r.propose()
        q = r.propose(args={"title": "reworded", "when": "x"})
        self.assertEqual((q.effect_id, q.dispatchable), (p.effect_id, True))
        self.assertTrue(r.gw.dispatch(q.effect_id).dispatched)
        self.assertFalse(r.gw.dispatch(p.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 1)

    def test_rule_1_also_covers_a_confirmed_effect(self):
        r = self.rig("clean")
        p = r.propose(goal="local")
        r.gw.dispatch(p.effect_id)
        self.assertEqual(r.run(r.policy("local"), p.effect_id).status, CONFIRMED)
        q = r.propose(goal="local")
        self.assertEqual((q.resolution, q.effect_id, q.dispatchable), ("same_effect", p.effect_id, False))
        self.assertFalse(r.gw.dispatch(q.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 1)

    def test_rule_2_suspected_same_refuses_dispatch_and_returns_the_handle(self):
        r = self.rig()
        p = r.propose(task="t1")
        r.gw.dispatch(p.effect_id)
        q = r.propose(task="t2", args={"title": "  LUNCH with bob!!", "when": "2026-11-26   12:00"})
        self.assertEqual((q.resolution, q.rule, q.effect_id, q.dispatchable), ("suspected_same", 2, p.effect_id, False))
        self.assertEqual(q.candidates, (p.effect_id,))
        self.assertEqual(len(r.store.effects()), 1)                # no effect, no attempt, no permit was created
        self.assertFalse(r.gw.dispatch(q.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 1)

    def test_rule_2_needs_same_app_account_operation_and_an_unresolved_effect(self):
        r = self.rig("clean")
        p = r.propose(task="t1", goal="local")
        r.gw.dispatch(p.effect_id)
        self.assertEqual(r.gw.propose("t2", "simapp", "other-account", "create_event", dict(ARGS), "local").resolution, "new")
        self.assertEqual(r.gw.propose("t3", "simapp", "acct", "delete_event", dict(ARGS), "local").resolution, "new")
        self.assertEqual(r.propose(task="t4", goal="local", args=dict(ARGS, title="Lunch with Rob")).resolution, "new")
        self.assertEqual(r.run(r.policy("local"), p.effect_id).status, CONFIRMED)
        self.assertEqual(r.propose(task="t5", goal="local").resolution, "new")       # the first one is resolved now

    def test_rule_2_can_be_switched_off_for_measurement(self):
        r = self.rig(gateway_kw={"rule2": False})
        r.gw.dispatch(r.propose(task="t1").effect_id)
        self.assertEqual(r.propose(task="t2").resolution, "new")

    def test_user_authority_splits_a_suspected_proposal(self):
        r = self.rig()
        a = r.propose(task="t1")
        r.gw.dispatch(a.effect_id)
        b = r.propose(task="t2")
        with self.assertRaises(Exception):
            r.gw.authorize_distinct(b, {"note": "no acceptance"})
        b2 = r.gw.authorize_distinct(b, USER)
        self.assertNotEqual(b2.effect_id, a.effect_id)
        self.assertEqual((b2.resolution, b2.dispatchable), ("user_distinct", True))
        att = r.store.attempts(b2.effect_id)
        self.assertEqual([(x["attempt_no"], x["authority"]) for x in att], [(1, "user")])
        rec = r.store.authorities(b2.effect_id)[0]
        self.assertEqual((rec["authority"], rec["evidence"]["suspected_same_as"]), ("user", a.effect_id))
        self.assertTrue(r.gw.dispatch(b2.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 2)
        self.assertEqual(r.propose(task="t2").effect_id, b2.effect_id)               # rule 1 now finds it
        with self.assertRaises(Exception):                                            # a proposal is split once
            r.gw.authorize_distinct(b, USER)

    def test_unknown_app_or_goal_scope(self):
        r = self.rig()
        with self.assertRaises(ValueError):
            r.gw.propose("t", "otherapp", "acct", "op", {}, "local")
        with self.assertRaises(ValueError):
            r.propose(goal="cosmic")

    def test_simadapter_satisfies_the_protocol(self):
        self.assertIsInstance(self.rig().adapter, Adapter)


class DispatchTest(RigCase):
    def test_dispatch_once_and_hook_order(self):
        seen = []
        r = self.rig(hook=lambda name, ctx: seen.append((name, len(r.world.taps()),
                                                        r.store.db.in_transaction)))
        p = r.propose()
        res = r.gw.dispatch(p.effect_id)
        self.assertTrue(res.dispatched)
        self.assertEqual((res.attempt, res.status, res.authority), (1, MAY_HAVE_DISPATCHED, "first"))
        # before the commit: inside the transaction, no tap; after the commit: outside, still no tap; then the tap
        self.assertEqual(seen, [("before_permit_commit", 0, True), ("after_permit_commit_before_tap", 0, False),
                                ("after_tap_before_observation", 1, False)])
        again = r.gw.dispatch(p.effect_id)
        self.assertEqual((again.dispatched, again.reason), (False, "refused:status_may_have_dispatched"))
        self.assertEqual(len(r.world.taps()), 1)
        self.assertIsNotNone(r.store.attempts(p.effect_id)[0]["t_dispatched"])

    def test_crash_before_commit_leaves_prepared_and_no_tap(self):
        r = self.rig(hook=raise_at("before_permit_commit"))
        p = r.propose()
        with self.assertRaises(Crash):
            r.gw.dispatch(p.effect_id)
        gw = r.restart()
        self.assertEqual(gw.effect(p.effect_id)["status"], PREPARED)
        self.assertEqual(len(r.world.taps()), 0)
        self.assertTrue(gw.dispatch(p.effect_id).dispatched)      # the permit was never consumed
        self.assertEqual(len(r.world.taps()), 1)

    def test_crash_after_commit_before_tap_cannot_dispatch_after_restart(self):
        r = self.rig(hook=raise_at("after_permit_commit_before_tap"))
        p = r.propose()
        with self.assertRaises(Crash):
            r.gw.dispatch(p.effect_id)
        gw = r.restart()
        self.assertEqual(gw.effect(p.effect_id)["status"], MAY_HAVE_DISPATCHED)
        for _ in range(3):
            self.assertFalse(gw.dispatch(p.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 0)                  # MAY_HAVE_DISPATCHED although nothing was tapped
        self.assertEqual([e["effect_id"] for e in gw.pending()], [p.effect_id])

    def test_crash_after_tap(self):
        r = self.rig(hook=raise_at("after_tap_before_observation"))
        p = r.propose()
        with self.assertRaises(Crash):
            r.gw.dispatch(p.effect_id)
        gw = r.restart()
        self.assertFalse(gw.dispatch(p.effect_id).dispatched)
        self.assertEqual(len(r.world.taps()), 1)

    def test_adapter_failure_during_the_tap_stays_ambiguous(self):
        r = self.rig()
        p = r.propose()

        def broken(effect, attempt):
            raise RuntimeError("adb lost the device")
        r.adapter.dispatch = broken
        with self.assertRaises(RuntimeError):
            r.gw.dispatch(p.effect_id)
        self.assertEqual(r.gw.effect(p.effect_id)["status"], MAY_HAVE_DISPATCHED)
        self.assertFalse(r.restart().dispatch(p.effect_id).dispatched)

    def test_two_gateways_race_for_one_permit(self):
        """Two connections (as two processes would have) dispatch the same effect at once."""
        r = self.rig()
        for i in range(25):
            p = r.propose(task="race-%d" % i, args={"title": "race %d" % i})
            results, barrier = [], threading.Barrier(2)

            def worker():
                store = Store(r.path, clock=r.world.now)
                try:
                    gw = Gateway(store, _CountingAdapter(r.world, taps))
                    barrier.wait()
                    results.append(gw.dispatch(p.effect_id).dispatched)
                finally:
                    store.close()
            taps = []
            threads = [threading.Thread(target=worker) for _ in range(2)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            self.assertEqual(sorted(results), [False, True], i)
            self.assertEqual(len(taps), 1, i)


class _CountingAdapter(SimAdapter):
    """Counts taps without touching the (single-connection) simulated world from two threads."""

    def __init__(self, world, taps):
        self.app, self.goal_scopes, self.taps = "simapp", ("local", "remote"), taps
        self.lock = threading.Lock()

    def dispatch(self, effect, attempt):
        with self.lock:
            self.taps.append((effect["effect_id"], attempt))


class AuthorityTest(RigCase):
    def dispatched(self, r, goal="remote", **kw):
        p = r.propose(goal=goal, **kw)
        r.gw.dispatch(p.effect_id)
        return p.effect_id

    def test_first_cannot_be_authorised_and_unknown_is_rejected(self):
        r = self.rig()
        eid = self.dispatched(r)
        with self.assertRaises(ValueError):
            r.gw.authorize(eid, "first", {})
        with self.assertRaises(ValueError):
            r.gw.authorize(eid, "because_i_said_so", {})

    def test_native_resume_creates_no_permit_and_enables_advance(self):
        r = self.rig("pending_not_sent")
        eid = self.dispatched(r)
        with self.assertRaises(ActionNotAllowed):                 # advance needs native_resume on record
            r.gw.act(eid, "trigger_sync")
        self.assertEqual(r.world.truth("x")["sync_taps"], 0)
        refused = r.gw.authorize(eid, "native_resume", {"native_pending": None})
        self.assertEqual((refused.granted, refused.reason), (False, "refused:no_pending_evidence"))
        reading = r.gw.observe(eid, "outbox_view")
        self.assertEqual((reading.value, reading.origin), (1, "pending"))
        ok = r.gw.authorize(eid, "native_resume", {"observation_ids": [reading.obs_id]})
        self.assertEqual((ok.granted, ok.permit_id, ok.attempt), (True, None, 1))
        self.assertEqual(r.gw.effect(eid)["status"], PENDING)
        self.assertEqual(len(r.store.attempts(eid)), 1)
        self.assertFalse(r.gw.dispatch(eid).dispatched)           # native_resume is not a permit
        r.gw.act(eid, "trigger_sync")
        self.assertEqual(r.world.truth("x")["sync_taps"], 1)
        self.assertEqual(len(r.world.taps()), 1)

    def test_terminal_absence_makes_exactly_one_new_permit(self):
        r = self.rig("not_applied")
        eid = self.dispatched(r)
        for evidence in ({"policy_hash": "h"}, {"policy_hash": "h", "reason": "timeout"},
                         {"policy_hash": "h", "reason": "force_stop", "observation_ids": []}):
            self.assertFalse(r.gw.authorize(eid, "terminal_absence", evidence).granted, evidence)
        ids = [r.gw.observe(eid, a).obs_id for a in ("readback_view", "search_view")]
        self.assertFalse(r.gw.authorize(eid, "terminal_absence", {"observation_ids": ids}).granted)   # no policy hash
        ok = r.gw.authorize(eid, "terminal_absence", {"policy_hash": "h", "observation_ids": ids})
        self.assertTrue(ok.granted)
        self.assertEqual((ok.attempt, r.gw.effect(eid)["status"]), (2, REISSUE_AUTHORIZED))
        self.assertEqual(r.store.permit(ok.permit_id)["state"], "unconsumed")
        self.assertFalse(r.store.authorities(eid)[-1]["evidence"]["certified"])
        self.assertTrue(r.gw.dispatch(eid).dispatched)
        self.assertFalse(r.gw.dispatch(eid).dispatched)
        self.assertEqual([(t["effect_id"], t["attempt"]) for t in r.world.taps()], [(eid, 1), (eid, 2)])
        ids = [r.gw.observe(eid, "readback_view").obs_id]
        again = r.gw.authorize(eid, "terminal_absence", {"policy_hash": "h", "observation_ids": ids})
        self.assertEqual((again.granted, again.reason), (False, "refused:reissue_already_used"))

    def test_unavailable_reading_is_not_absence(self):
        r = self.rig("not_applied", adapter_kw={"unavailable": ("readback_view",)})
        eid = self.dispatched(r)
        reading = r.gw.observe(eid, "readback_view")
        self.assertIsNone(reading.value)
        res = r.gw.authorize(eid, "terminal_absence", {"policy_hash": "h", "observation_ids": [reading.obs_id]})
        self.assertEqual((res.granted, res.reason), (False, "refused:not_absence_evidence"))

    def test_certificate_can_be_required(self):
        r = self.rig("not_applied", gateway_kw={"require_certificate": True})
        eid = self.dispatched(r)
        ids = [r.gw.observe(eid, "readback_view").obs_id]
        res = r.gw.authorize(eid, "terminal_absence", {"policy_hash": "h", "observation_ids": ids})
        self.assertEqual((res.granted, res.reason), (False, "refused:policy_not_certified"))
        records = [{"effect_id": "e%d" % i, "context": "c", "policy_hash": "h", "dup": 0, "false_completion": 0,
                    "status": "CONFIRMED"} for i in range(40)]
        r.gw.certificates["h"] = certify(records, 0.10, 0.10)
        res = r.gw.authorize(eid, "terminal_absence", {"policy_hash": "h", "observation_ids": ids})
        self.assertTrue(res.granted)
        self.assertTrue(r.store.authorities(eid)[-1]["evidence"]["certified"])

    def test_user_authority(self):
        r = self.rig("applies_late", late_delay_s=1000)
        eid = self.dispatched(r)
        self.assertFalse(r.gw.authorize(eid, "user", {}).granted)
        ok = r.gw.authorize(eid, "user", USER)
        self.assertEqual((ok.granted, ok.attempt), (True, 2))
        self.assertTrue(r.gw.dispatch(eid).dispatched)
        self.assertEqual(len(r.world.taps()), 2)
        self.assertEqual([a["authority"] for a in r.store.attempts(eid)], ["first", "user"])

    def test_no_authority_on_an_undispatched_or_confirmed_effect(self):
        r = self.rig("clean")
        p = r.propose(goal="local")
        self.assertFalse(r.gw.authorize(p.effect_id, "user", USER).granted)           # the first permit is unconsumed
        r.gw.dispatch(p.effect_id)
        self.assertEqual(r.run(r.policy("local"), p.effect_id).status, CONFIRMED)
        self.assertFalse(r.gw.authorize(p.effect_id, "user", USER).granted)
        self.assertEqual(len(r.store.attempts(p.effect_id)), 1)

    def test_create_and_unknown_actions_are_never_run(self):
        r = self.rig()
        eid = self.dispatched(r)
        calls = dict(r.adapter.calls)
        for action in ("compose_again", "mystery_button", "no_such_action"):
            with self.assertRaises(ActionNotAllowed):
                r.gw.observe(eid, action)
            with self.assertRaises(ActionNotAllowed):
                r.gw.act(eid, action)
        with self.assertRaises(ActionNotAllowed):
            r.gw.observe(eid, "refresh_list")                     # a refresh is not a reading
        with self.assertRaises(ActionNotAllowed):
            r.gw.act(eid, "search_view")
        self.assertEqual(r.adapter.calls, calls)
        r.gw.act(eid, "refresh_list")                             # refresh needs no authority

    def test_status_hooks_and_i4_through_the_gateway(self):
        seen = []
        r = self.rig("clean", hook=lambda name, ctx: seen.append(name))
        eid = self.dispatched(r, goal="remote")
        local = r.gw.observe(eid, "search_view")
        self.assertEqual(local.value, 1)
        with self.assertRaises(Exception):                        # a local reading cannot confirm a remote goal
            r.gw.settle(eid, CONFIRMED, "wrong scope", local.obs_id)
        self.assertEqual(r.gw.effect(eid)["status"], MAY_HAVE_DISPATCHED)
        del seen[:]
        self.assertTrue(r.gw.settle(eid, UNRESOLVED, "t"))
        self.assertFalse(r.gw.settle(eid, UNRESOLVED, "t"))
        self.assertEqual(seen, ["before_status_commit", "after_status_commit"])
        self.assertEqual(set(HOOKS), {"before_permit_commit", "after_permit_commit_before_tap",
                                      "after_tap_before_observation", "between_observations",
                                      "before_status_commit", "after_status_commit"})


if __name__ == "__main__":
    unittest.main()
