"""Version 2: the crash points inside the policy interpreter, the authority transaction and the scheduler."""
import os
import unittest

from _util import Rig, RigCase

import e0_lib as L
from gx import (ALL_HOOKS, CONFIRMED, HOOKS, MAY_HAVE_DISPATCHED, NEW_HOOKS, PENDING, REISSUE_AUTHORIZED, UNRESOLVED, Backoff,
                Crash, Scheduler, event_driven, raise_at)
from gx.audit import audit

SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "e0_crash_points.py")
USER = {"user_accepted": True, "by": "test"}


def nviol(r):
    return sum(r["violations"].values())


class HookWindowsTest(RigCase):
    def recorded(self, mode, goal="remote", **world_kw):
        seen = []
        r = self.rig(mode, hook=lambda name, context: seen.append((name, dict(context))), **world_kw)
        p = r.propose(goal=goal)
        r.gw.dispatch(p.effect_id)
        r.run(r.policy(goal), p.effect_id)
        return r, p.effect_id, seen

    def test_the_hook_lists(self):
        self.assertEqual(len(HOOKS), 6)
        self.assertEqual(len(NEW_HOOKS), 8)
        self.assertEqual(ALL_HOOKS, HOOKS + NEW_HOOKS)

    def test_reissue_path_fires_the_three_reissue_hooks_in_order(self):
        r, eid, seen = self.recorded("not_applied")
        names = [n for n, _ in seen]
        i = names.index("after_reading_before_authority")
        self.assertEqual(seen[i][1]["authority"], "terminal_absence")
        self.assertEqual(names[i - 1], "between_observations")              # right after the last recorded reading
        self.assertEqual(names[i + 1:i + 6], ["after_authority_grant_before_new_attempt", "before_status_commit",
                                              "after_status_commit", "after_reissue_permit_before_dispatch",
                                              "before_permit_commit"])
        self.assertEqual(r.gw.effect(eid)["status"], CONFIRMED)

    def test_native_resume_and_advance_hooks(self):
        r, eid, seen = self.recorded("pending_not_sent")
        names = [n for n, _ in seen]
        i = names.index("after_reading_before_authority")
        self.assertEqual(seen[i][1]["authority"], "native_resume")
        j = names.index("after_advance_action_before_record")
        self.assertEqual(seen[j][1]["effect_class"], "advance")
        self.assertEqual(names[j + 1:j + 3], ["between_observations", "after_advance_before_reading"])
        self.assertGreater(j, i)                                             # advance only after native_resume is on record

    def test_scheduler_hooks(self):
        seen = []
        r = self.rig("not_applied", hook=lambda name, context: seen.append(name))
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        r.gw.settle(p.effect_id, UNRESOLVED, "t")
        del seen[:]
        Scheduler(r.gw, r.policy(), event_driven(("sync_finished",), Backoff(5, 2, 60)), clock=r.world.now, sleep=r.world.sleep,
                  events=r.bus).run(12)
        self.assertEqual(seen[0], "after_wakeup_before_check")
        self.assertEqual(seen[-1], "after_check_before_reschedule")
        self.assertEqual(seen.count("after_wakeup_before_check"), seen.count("after_check_before_reschedule"))


class KillAtNewHooksTest(RigCase):
    def killed(self, mode, hook, k=1):
        r = self.rig(mode, hook=raise_at(hook, k))
        p = r.propose()
        with self.assertRaises(Crash):
            r.gw.dispatch(p.effect_id)
            r.run(r.policy(), p.effect_id)
        r.restart()
        return r, p.effect_id

    def check(self, r):
        report = audit(r.path, r.world.taps(), shared_clock=True)
        self.assertTrue(report["ok"], report["violations"])
        self.assertLessEqual(report["max_taps_per_permit"], 1)

    def test_between_the_reading_and_the_authority(self):
        r, eid = self.killed("not_applied", "after_reading_before_authority")
        self.assertEqual((r.gw.effect(eid)["status"], r.store.authorities(eid), len(r.store.attempts(eid))),
                         (MAY_HAVE_DISPATCHED, [], 1))
        self.check(r)
        self.assertEqual(r.run(r.policy(), eid).status, CONFIRMED)           # reads again, then one reissue
        self.assertEqual(len(r.world.taps()), 2)
        self.check(r)

    def test_inside_the_authority_transaction_nothing_is_left_behind(self):
        r, eid = self.killed("not_applied", "after_authority_grant_before_new_attempt")
        self.assertEqual(r.store.authorities(eid), [])                       # the authority row rolled back with the rest
        self.assertEqual([a["status"] for a in r.store.attempts(eid)], [MAY_HAVE_DISPATCHED])
        self.assertEqual(r.store.db.execute("SELECT COUNT(*) FROM permits").fetchone()[0], 1)
        self.check(r)

    def test_between_the_reissue_permit_and_its_dispatch(self):
        r, eid = self.killed("not_applied", "after_reissue_permit_before_dispatch")
        e = r.gw.effect(eid)
        self.assertEqual((e["status"], e["attempt"], len(r.world.taps())), (REISSUE_AUTHORIZED, 2, 1))
        self.assertEqual([x["effect_id"] for x in r.gw.pending()], [eid])
        self.check(r)
        traj = r.run(r.policy(), eid)                                        # the restart continues on the recorded authority
        self.assertEqual((traj.status, traj.reissued), (CONFIRMED, True))
        self.assertEqual([(t["effect_id"], t["attempt"]) for t in r.world.taps()], [(eid, 1), (eid, 2)])
        self.check(r)

    def test_between_an_advance_action_and_its_record(self):
        r, eid = self.killed("pending_not_sent", "after_advance_action_before_record")
        self.assertEqual(r.world.truth("x")["sync_taps"], 1)                 # the app's own sync ran once, unrecorded
        self.assertEqual(r.gw.effect(eid)["status"], PENDING)
        self.check(r)
        self.assertEqual(r.run(r.policy(), eid).status, CONFIRMED)
        truth = r.world.truth(r.gw.effect(eid)["arguments_normalised"])
        self.assertEqual((truth["server_instances"], truth["taps"]), (1, 1))  # a repeated native resend is idempotent
        self.check(r)

    def test_every_new_hook_once_in_every_world_it_fires_in(self):
        n = 0
        for world in list(L.WORLDS) + list(L.MORE_WORLDS):
            fired = L.run_trial(L.Trial(world, "remote"))["main_firings"]
            for hook in NEW_HOOKS:
                if not fired.get(hook):
                    continue
                r = L.run_trial(L.Trial(world, "remote", hook, 1))
                n += 1
                self.assertTrue(r["kill_reached"], r)
                self.assertEqual(nviol(r), 0, r)
                self.assertLessEqual(r["max_taps_per_permit"], 1, r)
        self.assertGreaterEqual(n, 20)

    def test_lifecycle_scripts_with_a_kill(self):
        for script, world, hook in (("abandon_before_dispatch", "not_applied", "before_status_commit"),
                                    ("abandon_after_dispatch", "applied_reply_lost", "after_status_commit"),
                                    ("abandon_after_policy", "not_applied_twice", "after_wakeup_before_check"),
                                    ("user_reissue", "not_applied_twice", "after_authority_grant_before_new_attempt"),
                                    ("deadline_3", "not_applied", "after_expiry_commit_before_notify"),
                                    ("deadline_12", "applies_late_beyond_wait", "after_check_before_reschedule"),
                                    ("agent_misuse", "not_applied_twice", "after_reissue_permit_before_dispatch")):
            r = L.run_trial(L.Trial(world, "remote", hook, 1, script=script))
            self.assertTrue(r["kill_reached"], (script, r))
            self.assertEqual(nviol(r), 0, (script, r))
            self.assertLessEqual(r["max_taps_per_permit"], 1)
            if script.startswith("abandon"):
                self.assertIn(r["status"], ("ABANDONED", "CONFIRMED"))
                self.assertFalse(r["dispatch_after_abandon"])
                self.assertFalse(r["in_pending"])
            if script.startswith("deadline"):
                self.assertEqual((r["expired"], r["expiry_notices_in_queue"], r["reissue_after_deadline"],
                                  r["notices_never_delivered"]), (True, 1, 0, 0), r)
            if script == "agent_misuse":
                self.assertEqual(r["doors_opened"], [])

    def test_real_sigkill_at_new_hooks_and_a_mixed_chain(self):
        for hook, world, script in (("after_authority_grant_before_new_attempt", "not_applied", "none"),
                                    ("after_wakeup_before_check", "not_applied_twice", "none"),
                                    ("after_expiry_commit_before_notify", "not_applied", "deadline_3")):
            r = L.run_sigkill_trial(L.Trial(world, "remote", hook, 1, script=script), "self", True, SCRIPT)
            self.assertEqual((r["child_returncode"], r["recover_returncode"], nviol(r)), (-9, 0, 0), r)
        chain = L.run_mixed_chain("not_applied_twice", "remote", [0.05, 0.12], 3, SCRIPT, rounds=3, batch=4)
        self.assertEqual((chain["final_returncode"], nviol(chain)), (0, 0), chain)
        self.assertEqual(len(chain["kills"]), 2)
        self.assertLessEqual(chain["max_taps_per_permit"], 1)


if __name__ == "__main__":
    unittest.main()
