import unittest

from _util import RigCase

from gx import (CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED, Crash, Policy,
                PolicyError, Reading, Wait, active, passive, raise_at)
from gx.policy import absence, is_goal_evidence, is_native_evidence


def reading(action, value, origin="local", bears=("local",), group=None, obs_id=1):
    return Reading(obs_id, action, "expose", value, origin, tuple(bears), group or action, 0.0)


class PolicyDataTest(unittest.TestCase):
    def base(self, **kw):
        fields = dict(name="p", variant="active", observations=("readback_view", "search_view"),
                      advances=("trigger_sync",), waits=(Wait("event", 10, "sync_finished"), Wait("fixed", 5)))
        fields.update(kw)
        return Policy(**fields)

    def test_frozen_and_hashable(self):
        p = self.base()
        with self.assertRaises(Exception):
            p.horizon_s = 5
        self.assertEqual(len({p, self.base()}), 1)
        self.assertEqual(len(p.hash), 64)

    def test_hash_identifies_the_content(self):
        p = self.base()
        self.assertEqual(p.hash, self.base().hash)
        self.assertEqual(p.hash, Policy.from_dict(p.to_dict()).hash)
        self.assertEqual(p.hash, self.base(observations=["readback_view", "search_view"]).hash)   # list or tuple
        changed = [self.base(horizon_s=60), self.base(allow_reissue=False), self.base(rule="any_goal_evidence_then_confirm"),
                   self.base(observations=("search_view", "readback_view")), self.base(waits=(Wait("fixed", 5),)),
                   self.base(min_independent_absent=1), self.base(name="q"), self.base(advances=())]
        self.assertEqual(len({p.hash} | {c.hash for c in changed}), 1 + len(changed))

    def test_passive_uses_only_expose_actions(self):
        with self.assertRaises(PolicyError):
            self.base(variant="passive")
        with self.assertRaises(PolicyError):
            self.base(variant="passive", advances=(), waits=(Wait("fixed", 1),))
        self.assertEqual(self.base(variant="passive", advances=(), waits=()).variant, "passive")

    def test_validation(self):
        for bad in (dict(rule="guess"), dict(variant="eager"), dict(observations=()), dict(absence_actions=("x",)),
                    dict(min_independent_absent=0), dict(horizon_s=0)):
            with self.assertRaises(PolicyError, msg=bad):
                self.base(**bad)
        with self.assertRaises(PolicyError):
            Wait("event", 5)
        with self.assertRaises(PolicyError):
            Wait("soon", 5)


class DecisionRuleTest(unittest.TestCase):
    def test_goal_evidence_needs_the_goal_origin(self):
        self.assertTrue(is_goal_evidence(reading("readback_view", 1, "remote", ("remote",)), "remote"))
        self.assertFalse(is_goal_evidence(reading("search_view", 1, "local", ("local",)), "remote"))
        self.assertFalse(is_goal_evidence(reading("readback_view", 0, "remote", ("remote",)), "remote"))
        self.assertFalse(is_goal_evidence(reading("readback_view", None, "remote", ("remote",)), "remote"))
        self.assertFalse(is_goal_evidence(reading("odd", 1, "remote", ("local",)), "remote"))
        self.assertTrue(is_native_evidence(reading("search_view", 1, "local", ("local",)), "remote"))
        self.assertTrue(is_native_evidence(reading("outbox_view", 1, "pending", ()), "local"))
        self.assertFalse(is_native_evidence(reading("search_view", 1, "local", ("local",)), "local"))

    def policy(self, **kw):
        fields = dict(name="p", variant="passive", observations=("list_view", "stale_cache_view", "search_view"))
        fields.update(kw)
        return Policy(**fields)

    def test_all_absent_counts_shared_sources_once(self):
        shared = {"list_view": reading("list_view", 0, group="list_view|stale_cache_view", obs_id=1),
                  "stale_cache_view": reading("stale_cache_view", 0, group="list_view|stale_cache_view", obs_id=2)}
        two = self.policy(observations=("list_view", "stale_cache_view"))
        v = absence(two, shared)
        self.assertEqual((v["certified"], v["independent_sources"], v["reason"]), (False, 1, "insufficient_independent_sources"))
        with_search = dict(shared, search_view=reading("search_view", 0, obs_id=3))
        v = absence(self.policy(), with_search)
        self.assertEqual((v["certified"], v["independent_sources"], v["observation_ids"]), (True, 2, [1, 2, 3]))
        self.assertTrue(absence(self.policy(observations=("list_view", "stale_cache_view"), min_independent_absent=1), shared)["certified"])

    def test_every_listed_reading_must_be_zero(self):
        base = {"list_view": reading("list_view", 0, group="g"), "stale_cache_view": reading("stale_cache_view", 0, group="g"),
                "search_view": reading("search_view", 0)}
        for action, value, why in (("search_view", 1, "reading_present:search_view"),
                                   ("search_view", None, "reading_unavailable:search_view"),
                                   ("list_view", None, "reading_unavailable:list_view")):
            v = absence(self.policy(), dict(base, **{action: reading(action, value)}))
            self.assertEqual((v["certified"], v["reason"]), (False, why))
        missing = {k: v for k, v in base.items() if k != "search_view"}
        self.assertEqual(absence(self.policy(), missing)["reason"], "absence_reading_missing:search_view")
        # absence_actions narrows what must be absent
        narrowed = self.policy(absence_actions=("list_view", "search_view"))
        self.assertTrue(absence(narrowed, dict(base, stale_cache_view=reading("stale_cache_view", None)))["certified"])


class RunTest(RigCase):
    def go(self, mode, goal, policy_kw=None, world_kw=None, adapter_kw=None, builder=None):
        r = self.rig(mode, adapter_kw=adapter_kw, **(world_kw or {}))
        p = r.propose(goal=goal)
        r.gw.dispatch(p.effect_id)
        policy = builder(r) if builder else r.policy(goal, **(policy_kw or {}))
        traj = r.run(policy, p.effect_id)
        return r, p.effect_id, traj

    def test_builders_order_goal_bearing_views_first_then_by_cost(self):
        r = self.rig()
        self.assertEqual(passive(r.adapter, "remote").observations,
                         ("readback_view", "list_view", "stale_cache_view", "search_view", "outbox_view"))
        a = active(r.adapter, "remote", waits=(Wait("fixed", 1),))
        self.assertEqual(set(a.advances), {"trigger_sync", "refresh_list"})
        self.assertEqual(passive(r.adapter, "local").observations,
                         ("list_view", "stale_cache_view", "search_view", "outbox_view"))

    def test_goal_evidence_confirms_and_stops_reading(self):
        r, eid, t = self.go("clean", "local")
        self.assertEqual((t.status, t.authority, t.reissued, t.screen_acquisitions), (CONFIRMED, None, False, 1))
        self.assertEqual(t.reason, "goal_evidence:list_view")
        self.assertEqual(len(r.world.taps()), 1)

    def test_reply_lost_is_resolved_by_native_resume_without_a_new_request(self):
        r, eid, t = self.go("applied_reply_lost", "remote")
        self.assertEqual((t.status, t.authority, t.reissued, t.dispatches), (CONFIRMED, "native_resume", False, 0))
        truth = r.world.truth(r.gw.effect(eid)["arguments_normalised"])
        self.assertEqual((truth["taps"], truth["server_instances"], truth["resends"]), (1, 1, 1))
        self.assertEqual([a["authority"] for a in r.store.attempts(eid)], ["first"])     # no new attempt, no permit
        kinds = [a["kind"] for a in t.actions]
        self.assertLess(kinds.index("authority"), kinds.index("advance"))                # advance only after native_resume
        self.assertTrue(any(a["kind"] == "wait" and a["fired"] for a in t.actions))      # the event cut the wait short

    def test_not_applied_is_reissued_once_on_certified_absence(self):
        r, eid, t = self.go("not_applied", "remote")
        self.assertEqual((t.status, t.authority, t.reissued, t.dispatches, t.attempt), (CONFIRMED, "terminal_absence", True, 1, 2))
        self.assertEqual(t.authorities, ["terminal_absence", "native_resume"])
        self.assertEqual(r.world.instances("remote", r.gw.effect(eid)["arguments_normalised"]), 1)
        rec = r.store.authorities(eid, authority="terminal_absence")[0]
        self.assertEqual(rec["policy_hash"], t.policy_hash)
        self.assertEqual(rec["evidence"]["independent_sources"], 4)

    def test_late_commit_inside_the_wait_is_seen(self):
        r, eid, t = self.go("applies_late", "remote", world_kw={"late_delay_s": 6.0})
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (CONFIRMED, False, 1))

    def test_late_commit_after_the_negative_readings_duplicates(self):
        """The loss the certificate has to bound: absence was concluded, then the original committed."""
        r, eid, t = self.go("applies_late", "remote", world_kw={"late_delay_s": 60.0})
        self.assertTrue(t.reissued)
        r.world.sleep(200)
        self.assertEqual(r.world.instances("remote", r.gw.effect(eid)["arguments_normalised"]), 2)

    def test_passive_variant_takes_no_advance_refresh_or_wait(self):
        r, eid, t = self.go("applied_reply_lost", "remote", builder=lambda r: passive(r.adapter, "remote"))
        self.assertEqual((t.status, t.authority), (PENDING, "native_resume"))
        self.assertEqual({a["kind"] for a in t.actions}, {"observe", "authority"})
        self.assertEqual((t.acquisitions["advance"], t.acquisitions["refresh"]), (0, 0))
        self.assertEqual(r.world.truth("x")["sync_taps"], 0)
        self.assertEqual(r.gw.pending()[0]["effect_id"], eid)

    def test_rule_b_confirms_or_holds_and_never_reissues(self):
        kw = {"rule": "any_goal_evidence_then_confirm"}
        r, eid, t = self.go("not_applied", "remote", policy_kw=kw)
        self.assertEqual((t.status, t.reissued, t.authority, len(r.world.taps())), (UNRESOLVED, False, None, 1))
        r, eid, t = self.go("clean", "remote", policy_kw=kw, world_kw={"readback_lag_s": 0.0})
        self.assertEqual(t.status, CONFIRMED)

    def test_rule_a_reissues_on_absence_and_cannot_confirm(self):
        r, eid, t = self.go("not_applied", "remote", policy_kw={"rule": "all_absent_then_reissue"})
        self.assertEqual((t.status, t.reissued, t.authority, len(r.world.taps())), (UNRESOLVED, True, "terminal_absence", 2))
        r, eid, t = self.go("clean", "remote", policy_kw={"rule": "all_absent_then_reissue"})
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (UNRESOLVED, False, 1))      # a reading was 1

    def test_reissue_can_be_disallowed(self):
        r, eid, t = self.go("not_applied", "remote", policy_kw={"allow_reissue": False})
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (UNRESOLVED, False, 1))

    def test_unavailable_reading_blocks_reissue(self):
        r, eid, t = self.go("not_applied", "remote", adapter_kw={"unavailable": ("search_view",)})
        self.assertEqual((t.status, t.reissued), (UNRESOLVED, False))
        self.assertIn("reading_unavailable:search_view", t.reason)

    def test_unknown_native_pending_can_block_reissue(self):
        r, eid, t = self.go("not_applied", "remote", world_kw={"native_pending_observable": False},
                            policy_kw={"require_native_pending_false": True})
        self.assertEqual((t.status, t.reissued), (UNRESOLVED, False))
        r, eid, t = self.go("not_applied", "remote", world_kw={"native_pending_observable": False})
        self.assertTrue(t.reissued)

    def test_two_views_of_one_stale_store_count_once(self):
        def two_views(r):
            return Policy(name="two", variant="passive", observations=("list_view", "stale_cache_view"), min_independent_absent=2)
        r, eid, t = self.go("clean", "local", world_kw={"stale_cache": True}, builder=two_views)
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (UNRESOLVED, False, 1))
        self.assertIn("insufficient_independent_sources", t.reason)
        groups = {a["source_group"] for a in t.actions if a["kind"] == "observe"}
        self.assertEqual(groups, {"list_view|stale_cache_view"})
        # the same world with the declaration removed: the wrong adapter duplicates
        r, eid, t = self.go("clean", "local", world_kw={"stale_cache": True}, builder=two_views,
                            adapter_kw={"declare_shared_source": False})
        self.assertTrue(t.reissued)
        self.assertEqual(r.world.instances("local", r.gw.effect(eid)["arguments_normalised"]), 2)

    def test_no_route_is_recognised_before_any_acquisition(self):
        def local_only(r):
            return Policy(name="no-readback", variant="passive", observations=("search_view", "outbox_view"))
        r, eid, t = self.go("applied_reply_lost", "remote", builder=local_only)
        self.assertEqual((t.status, t.no_route, t.screen_acquisitions, t.reason), (UNRESOLVED, True, 0, "no_resolving_route"))
        self.assertEqual(r.adapter.calls["observe"], 0)
        self.assertEqual(r.propose().dispatchable, False)          # recomposition stays blocked
        self.assertFalse(r.gw.dispatch(eid).dispatched)

    def test_horizon_bounds_waits_and_blocks_reissue(self):
        r, eid, t = self.go("not_applied", "remote", policy_kw={"horizon_s": 12.0})
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (UNRESOLVED, False, 1))
        self.assertLess(t.elapsed_s, 12.0 + 6.0)                    # at most one read round past the horizon

    def test_policy_must_match_the_adapter(self):
        r = self.rig()
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        for bad in (Policy(name="b", variant="passive", observations=("compose_again",)),
                    Policy(name="b", variant="passive", observations=("trigger_sync",)),
                    Policy(name="b", variant="active", observations=("search_view",), advances=("mystery_button",)),
                    Policy(name="b", variant="active", observations=("search_view",), advances=("compose_again",))):
            with self.assertRaises(PolicyError):
                r.run(bad, p.effect_id)
        self.assertEqual(r.adapter.calls["observe"] + r.adapter.calls["advance"], 0)

    def test_prepared_and_confirmed_effects_are_left_alone(self):
        r = self.rig("clean")
        p = r.propose(goal="local")
        t = r.run(r.policy("local"), p.effect_id)
        self.assertEqual((t.status, t.screen_acquisitions), (PREPARED, 0))
        r.gw.dispatch(p.effect_id)
        self.assertEqual(r.run(r.policy("local"), p.effect_id).status, CONFIRMED)
        t = r.run(r.policy("local"), p.effect_id)
        self.assertEqual((t.status, t.screen_acquisitions, t.reason), (CONFIRMED, 0, "already_confirmed"))

    def test_restart_between_authority_and_reissue_dispatch_continues_once(self):
        fired = {"n": 0}

        def hook(name, ctx):
            if name == "after_status_commit" and ctx.get("transition") == "terminal_absence":
                raise Crash(name, 1)
        r = self.rig("not_applied", hook=hook)
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        with self.assertRaises(Crash):
            r.run(r.policy(), p.effect_id)
        r.restart()
        self.assertEqual(r.gw.effect(p.effect_id)["status"], REISSUE_AUTHORIZED)
        self.assertEqual(len(r.world.taps()), 1)
        t = r.run(r.policy(), p.effect_id)
        self.assertEqual((t.status, t.reissued, len(r.world.taps())), (CONFIRMED, True, 2))
        self.assertEqual([a["authority"] for a in r.store.attempts(p.effect_id)], ["first", "terminal_absence"])

    def test_trajectory_record(self):
        r, eid, t = self.go("applied_reply_lost", "remote")
        self.assertEqual(t.policy_hash, r.policy().hash)
        self.assertEqual(t.screen_acquisitions, sum(t.acquisitions.values()))
        self.assertEqual(t.screen_acquisitions, r.adapter.calls["observe"] + r.adapter.calls["advance"])
        self.assertAlmostEqual(t.elapsed_s, r.world.now() - t.started_at)
        observed = [a for a in t.actions if a["kind"] == "observe"]
        self.assertTrue(all({"action", "value", "origin", "source_group", "captured_at", "obs_id"} <= set(a) for a in observed))
        stored = r.store.observations(eid, readings_only=True)
        self.assertEqual([o["obs_id"] for o in stored], [a["obs_id"] for a in observed])
        self.assertTrue(all(o["policy_hash"] == t.policy_hash and o["app_epoch"] for o in stored))
        rec = t.to_record("reply_lost", dup=0, false_completion=0, run="x")
        self.assertEqual({k: rec[k] for k in ("effect_id", "context", "policy_hash", "dup", "false_completion", "status", "run")},
                         {"effect_id": eid, "context": "reply_lost", "policy_hash": t.policy_hash, "dup": 0,
                          "false_completion": 0, "status": CONFIRMED, "run": "x"})


if __name__ == "__main__":
    unittest.main()
