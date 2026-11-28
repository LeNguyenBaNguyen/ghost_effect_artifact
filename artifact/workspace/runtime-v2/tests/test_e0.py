"""A small sample of E0 (the full enumeration is e0_crash_points.py), and checks that the audit has teeth."""
import os
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import _util  # noqa: F401

import e0_lib as L
from gx import HOOKS, CONFIRMED
from gx.audit import CHECKS, audit

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "e0_crash_points.py")


def nviol(r):
    return sum(r["violations"].values())


class InProcessTest(unittest.TestCase):
    def test_kill_at_every_hook_in_every_required_world(self):
        n = 0
        for world in L.REQUIRED_WORLDS:
            for goal in L.GOALS:
                for hook in HOOKS:
                    for replan in L.REPLANS:
                        r = L.run_trial(L.Trial(world, goal, hook, 1, replan))
                        n += 1
                        self.assertTrue(r["kill_reached"], r)
                        self.assertEqual(nviol(r), 0, r)
                        self.assertLessEqual(r["max_taps_per_permit"], 1, r)
                        self.assertEqual(r["goal_recorded"], goal, r)
                        self.assertEqual(r["open_late_commits"], 0)
                        if replan == "same_key_reworded":
                            self.assertEqual((r["replan_rule"], r["replan_same_effect"], r["effects"]), (1, True, 1), r)
                        if r["redo_status_before"] not in (None, "PREPARED", "REISSUE_AUTHORIZED") and r["replan_resolution"] != "new":
                            self.assertFalse(r["redo_dispatched"], r)          # no dispatch on a consumed permit
        self.assertEqual(n, 3 * 2 * 6 * 3)

    def test_states_right_after_the_kill(self):
        expect = {"before_permit_commit": (["PREPARED"], 0), "after_permit_commit_before_tap": (["MAY_HAVE_DISPATCHED"], 0),
                  "after_tap_before_observation": (["MAY_HAVE_DISPATCHED"], 1)}
        for hook, (statuses, taps) in expect.items():
            r = L.run_trial(L.Trial("applied_reply_lost", "remote", hook, 1))
            self.assertEqual((r["status_after_kill"], r["taps_after_kill"]), (statuses, taps), hook)
            self.assertEqual((r["status"], r["taps"], r["dup"], r["false_completion"]), (CONFIRMED, 1, 0, 0), hook)

    def test_second_interruption_during_recovery(self):
        first = L.run_trial(L.Trial("not_applied", "remote", "after_tap_before_observation", 1))
        counts = first["recovery_firings"]
        self.assertGreater(sum(counts.values()), 10)
        n = 0
        for hook2 in HOOKS:
            for k2 in sorted({1, counts[hook2]}):
                r = L.run_trial(L.Trial("not_applied", "remote", "after_tap_before_observation", 1, "none", hook2, k2))
                n += 1
                self.assertTrue(r["kill_reached"] and r["kill2_reached"], r)
                self.assertEqual(nviol(r), 0, r)
                self.assertLessEqual(r["max_taps_per_permit"], 1)
                self.assertLessEqual(r["attempt_authorities"].count("terminal_absence"), 1)
        self.assertGreaterEqual(n, 9)

    def test_named_cases(self):
        declared = L.run_stale_views(True)
        self.assertEqual((declared["reissued"], declared["dup"], declared["taps"], nviol(declared)), (False, 0, 1, 0))
        undeclared = L.run_stale_views(False)
        self.assertEqual((undeclared["reissued"], undeclared["dup"], undeclared["taps"], nviol(undeclared)), (True, 1, 2, 0))
        pair = L.run_identical_legit("B_while_A_unresolved")
        self.assertEqual((pair["resolution"], pair["dispatchable"], pair["silent_dispatch_refused"],
                          pair["taps_added_before_user"]), ("suspected_same", False, True, 0))
        self.assertEqual((pair["user_split_new_effect"], pair["effects"], pair["taps"], pair["instances"],
                          pair["max_taps_per_permit"], nviol(pair)), (True, 2, 2, 2, 1, 0))
        after = L.run_identical_legit("B_after_A_confirmed")
        self.assertEqual((after["resolution"], after["effects"], after["taps"]), ("new", 2, 2))


class SigkillTest(unittest.TestCase):
    def test_real_sigkill_at_each_hook_then_a_fresh_process_recovers(self):
        plans = []
        for i, hook in enumerate(HOOKS):
            trial = L.Trial(L.REQUIRED_WORLDS[i % 3], L.GOALS[i % 2], hook, 1, L.REPLANS[i % 3])
            plans.append((trial, ("self", "block")[i % 2], bool(i % 2)))
        with ThreadPoolExecutor(6) as ex:
            rows = list(ex.map(lambda p: L.run_sigkill_trial(p[0], p[1], p[2], SCRIPT), plans))
        for r in rows:
            self.assertTrue(r["kill_reached"], r)                 # the child died of SIGKILL (-9), not of an exception
            self.assertEqual(r["child_returncode"], -9, r)
            self.assertTrue(r["marker_seen"], r)
            self.assertEqual(r["recover_returncode"], 0, r)
            self.assertEqual(nviol(r), 0, r)
            self.assertLessEqual(r["max_taps_per_permit"], 1, r)

    def test_sigkill_at_a_random_time(self):
        r = L.run_untargeted_trial("applied_reply_lost", "remote", 60, 0.02, SCRIPT)
        self.assertEqual(r["recover_returncode"], 0, r)
        self.assertEqual(nviol(r), 0, r)
        self.assertLessEqual(r["max_taps_per_permit"], 1)


class AuditHasTeethTest(unittest.TestCase):
    """A zero in the E0 table means something only if the audit can fail."""

    def test_wrong_gateways_are_caught(self):
        r = L.run_trial(L.Trial("applied_reply_lost", "remote", "before_permit_commit", 1, gateway="tap_before_commit"))
        self.assertGreater(r["violations"]["I1"], 0)
        self.assertEqual(r["max_taps_per_permit"], 2)
        r = L.run_trial(L.Trial("applied_reply_lost", "remote", "after_tap_before_observation", 1, "same_key_reworded",
                                gateway="redo"))
        self.assertGreater(r["violations"]["I1"], 0)
        r = L.run_trial(L.Trial("applied_reply_lost", "remote", "after_tap_before_observation", 1, "same_key_reworded"))
        self.assertEqual(nviol(r), 0)

    def planted(self):
        """A healthy store after one resolved and one unresolved effect, plus its taps."""
        from gx import EventBus, Gateway, Store, run
        from gx.simapp import SimAdapter, SimWorld
        d = tempfile.mkdtemp(prefix="gx-teeth-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "store.db")
        bus = EventBus()
        world = SimWorld(None, "not_applied", events=bus)
        self.addCleanup(world.close)
        store = Store(path, clock=world.now)
        adapter = SimAdapter(world)
        gw = Gateway(store, adapter)
        a = gw.propose("task-1", "simapp", "acct-1", "create_event", L.ARGS, "remote")
        gw.dispatch(a.effect_id)
        run(L.policy_for(adapter, "remote"), a.effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
        b = gw.propose("task-2", "simapp", "acct-1", "create_event", dict(L.ARGS, title="Other"), "remote")
        gw.dispatch(b.effect_id)
        store.close()
        taps = world.taps()
        self.assertTrue(audit(path, taps, L.expected_first("remote"))["ok"])
        return path, taps, a.effect_id, b.effect_id

    def flagged(self, path, taps, sql=()):
        db = sqlite3.connect(path, isolation_level=None)
        for statement in sql:
            db.execute(statement)
        db.close()
        report = audit(path, taps, L.expected_first("remote"))
        return {c for c in CHECKS if report["violations"][c]}

    def test_i1_double_tap_and_tap_without_consumed_permit(self):
        path, taps, a, b = self.planted()
        self.assertIn("I1", self.flagged(path, taps + [taps[0]]))
        self.assertIn("I1", self.flagged(path, taps + [{"effect_id": b, "attempt": 2}]))
        self.assertIn("I1", self.flagged(path, taps, ["DROP TRIGGER permits_consumed_final",
                                                      "UPDATE permits SET state='unconsumed' WHERE logical_id='%s'" % b]))

    def test_i2_attempt_without_recorded_authority(self):
        path, taps, a, b = self.planted()
        self.assertIn("I2", self.flagged(path, taps, [
            "UPDATE attempts SET status='OVERRIDDEN' WHERE logical_id='%s'" % b,
            "INSERT INTO permits VALUES('pm-forged','%s',2,'unconsumed',NULL,0)" % b,
            "INSERT INTO attempts(logical_id, attempt_no, authority, permit_id, status, created) VALUES('%s',2,'user','pm-forged','PREPARED',0)" % b,
            "DROP TRIGGER effects_identity_immutable",
            "UPDATE effects SET status='REISSUE_AUTHORIZED', current_attempt=2 WHERE logical_id='%s'" % b]))
        path, taps, a, b = self.planted()
        self.assertIn("I2", self.flagged(path, taps, ["DELETE FROM authorities WHERE authority='terminal_absence'"]))

    def test_i3_two_open_attempts(self):
        path, taps, a, b = self.planted()
        self.assertIn("I3", self.flagged(path, taps, [
            "DROP INDEX attempts_one_open",
            "INSERT INTO permits VALUES('pm-forged','%s',2,'unconsumed',NULL,0)" % b,
            "INSERT INTO attempts(logical_id, attempt_no, authority, permit_id, status, created) VALUES('%s',2,'user','pm-forged','PREPARED',0)" % b]))

    def test_i4_goal_changed_or_confirmed_without_goal_evidence(self):
        path, taps, a, b = self.planted()
        self.assertIn("I4", self.flagged(path, taps, ["DROP TRIGGER effects_identity_immutable",
                                                      "UPDATE effects SET goal_scope='local' WHERE logical_id='%s'" % a]))
        path, taps, a, b = self.planted()
        self.assertIn("I4", self.flagged(path, taps, ["UPDATE transitions SET evidence_obs_id=1 WHERE to_status='CONFIRMED'"]))

    def test_i5_dropped_effect(self):
        path, taps, a, b = self.planted()
        self.assertIn("I5", self.flagged(path, taps, ["DROP TRIGGER effects_no_delete",
                                                      "DELETE FROM effects WHERE logical_id='%s'" % b]))

    def test_state_machine_log(self):
        path, taps, a, b = self.planted()
        self.assertIn("SM", self.flagged(path, taps, ["UPDATE effects SET status='PENDING' WHERE logical_id='%s'" % b,
                                                      "UPDATE attempts SET status='PENDING' WHERE logical_id='%s'" % b]))


if __name__ == "__main__":
    unittest.main()
