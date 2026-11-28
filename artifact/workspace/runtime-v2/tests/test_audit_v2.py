"""Version 2: the audit's new checks fail when they should, the mutants apply, the power-cut audit can see loss."""
import argparse
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

from _util import RigCase

import e0_lib as L
import mutants as M
import mutlog
import powercut
import powercut_guest
from gx import UNRESOLVED
from gx.audit import CHECKS, audit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER = {"user_accepted": True, "by": "test"}


class PlantedV2Test(RigCase):
    """One violation of each new check, planted with raw SQL on a healthy store."""

    def healthy(self):
        r = self.rig("not_applied")
        a = r.propose("a", deadline_s=5)                           # will expire, dispatched
        r.gw.dispatch(a.effect_id)
        b = r.propose("b", args={"title": "b"})                    # reissued once by the policy, then confirmed
        r.gw.dispatch(b.effect_id)
        r.run(r.policy(), b.effect_id)
        c = r.propose("c", args={"title": "c"})                    # abandoned before dispatch
        r.gw.abandon(c.effect_id, USER)
        d = r.propose("d", args={"title": "d"})                    # abandoned after dispatch
        r.gw.dispatch(d.effect_id)
        r.gw.abandon(d.effect_id, USER)
        r.gw.expire_due()
        r.store.close()
        self.ids = dict(a=a.effect_id, b=b.effect_id, c=c.effect_id, d=d.effect_id)
        self.assertEqual(self.flagged(r), set())
        return r

    def flagged(self, r, sql=(), taps=None, **kw):
        db = sqlite3.connect(r.path, isolation_level=None)
        for statement in sql:
            db.execute(statement)
        db.close()
        kw.setdefault("swept_at", r.world.now())
        report = audit(r.path, r.world.taps() if taps is None else taps, shared_clock=True, **kw)
        return {c for c in CHECKS if report["violations"][c]}

    def test_i1_tap_times_revoked_permit_and_dispatch_after_abandon(self):
        r = self.healthy()
        taps = r.world.taps()
        early = [dict(t, t=t["t"] - 5.0) if t["effect_id"] == self.ids["b"] and t["attempt"] == 1 else t for t in taps]
        self.assertIn("I1", self.flagged(r, taps=early))
        self.assertEqual(audit(r.path, early, swept_at=r.world.now())["violations"]["I1"], [])     # not without a shared clock
        self.assertIn("I1", self.flagged(r, taps=taps + [{"effect_id": self.ids["c"], "attempt": 1, "t": r.world.now()}]))
        self.assertIn("I1", self.flagged(r, taps=taps + [{"effect_id": self.ids["d"], "attempt": 2, "t": r.world.now()}]))
        late = [dict(t, t=r.world.now() + 1) if t["effect_id"] == self.ids["d"] else t for t in taps]
        self.assertIn("I1", self.flagged(r, taps=late))
        r = self.healthy()
        self.assertIn("I1", self.flagged(r, ["DROP TRIGGER permits_consumed_final",
                                             "UPDATE permits SET state='unconsumed' WHERE logical_id='%s'" % self.ids["c"]]))

    def test_i2_authority_without_its_attempt_and_positive_reading_before_absence(self):
        r = self.healthy()
        self.assertIn("I2", self.flagged(r, [
            "INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t) "
            "VALUES('%s',1,'terminal_absence',2,'{\"observation_ids\":[1]}','h',0)" % self.ids["a"]]))
        r = self.healthy()
        self.assertIn("I2", self.flagged(r, [
            "UPDATE observations SET value=1 WHERE obs_id=(SELECT MIN(obs_id) FROM observations WHERE logical_id='%s' "
            "AND attempt_no=1 AND effect_class='expose' AND origin='local')" % self.ids["b"]]))

    def test_i3_superseded_attempt_must_be_closed_as_its_successor_says(self):
        r = self.healthy()
        sql = ["UPDATE attempts SET status='OVERRIDDEN' WHERE logical_id='%s' AND attempt_no=1" % self.ids["b"]]
        self.assertEqual(self.flagged(r, sql), {"I3"})
        self.assertEqual(self.flagged(r, predecessor_check=False), set())

    def test_i4_abandoned_needs_the_user_authority(self):
        r = self.healthy()
        self.assertIn("I4", self.flagged(r, ["UPDATE transitions SET authority_id=NULL WHERE to_status='ABANDONED' "
                                             "AND logical_id='%s'" % self.ids["c"]]))
        r = self.healthy()
        self.assertIn("I4", self.flagged(r, ["UPDATE authorities SET evidence='{\"user_accepted\":\"yes\"}' "
                                             "WHERE decision='abandon' AND logical_id='%s'" % self.ids["d"]]))
        r = self.healthy()
        self.assertIn("I4", self.flagged(r, ["DROP TRIGGER effects_identity_immutable",
                                             "UPDATE effects SET deadline=deadline+100 WHERE logical_id='%s'" % self.ids["a"]]))

    def test_i5_orphans_and_handed_out_ids(self):
        r = self.healthy()
        self.assertIn("I5", self.flagged(r, known_effect_ids=["fx-never-stored"]))
        self.assertIn("I5", self.flagged(r, ["DROP TRIGGER effects_no_delete",
                                             "DELETE FROM effects WHERE logical_id='%s'" % self.ids["c"]]))

    def test_sm_nothing_leaves_a_final_state(self):
        r = self.healthy()
        self.assertIn("SM", self.flagged(r, [
            "INSERT INTO transitions(logical_id, attempt_no, from_status, to_status, reason, t) "
            "VALUES('%s',1,'ABANDONED','MAY_HAVE_DISPATCHED','forged',0)" % self.ids["c"]]))

    def test_ex_expiry(self):
        r = self.healthy()
        a = self.ids["a"]
        self.assertEqual(self.flagged(r, ["DROP TRIGGER notices_no_delete", "DELETE FROM notices WHERE logical_id='%s'" % a]), {"EX"})
        r = self.healthy()
        self.assertEqual(self.flagged(r, ["DROP TRIGGER effects_expiry_once",
                                          "UPDATE effects SET expired_at=NULL WHERE logical_id='%s'" % self.ids["a"]]), {"EX"})
        r = self.healthy()
        got = self.flagged(r, ["UPDATE authorities SET t=(SELECT deadline FROM effects WHERE logical_id='%s')+1 "
                               "WHERE authority='terminal_absence'" % self.ids["a"],
                               "DROP TRIGGER effects_identity_immutable",
                               "UPDATE effects SET deadline=(SELECT deadline FROM effects WHERE logical_id='%s') "
                               "WHERE logical_id='%s'" % (self.ids["a"], self.ids["b"])])
        self.assertIn("EX", got)                                   # a reissue recorded after the deadline


class ClockStepTest(RigCase):
    """Found by the power-cut campaign: the guest's wall clock was stepped back between a dispatch and
    an abandon, and the audit, which then compared the two timestamps, reported a dispatch after the
    abandon.  Order is now taken from the transition log."""

    def test_a_backward_clock_step_is_not_a_violation_and_is_reported(self):
        offset = [0.0]
        r = self.rig("not_applied")
        r.store.clock = lambda: r.world.now() + offset[0]
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        q = r.propose("q", args={"title": "q"})
        r.gw.dispatch(q.effect_id)
        r.gw.settle(q.effect_id, UNRESOLVED, "t")
        offset[0] = -5.0                                           # time sync steps the wall clock back
        self.assertTrue(r.gw.abandon(p.effect_id, USER).granted)
        self.assertTrue(r.gw.authorize(q.effect_id, "user", USER).granted)
        offset[0] = -9.0
        self.assertTrue(r.gw.dispatch(q.effect_id).dispatched)     # consumed "before" its authority by the clock
        permit_t = r.store.db.execute("SELECT consumed_at FROM permits WHERE logical_id=?", (p.effect_id,)).fetchone()[0]
        self.assertGreater(permit_t, r.store.transitions(p.effect_id)[-1]["t"])     # what the old check compared
        r.store.close()
        report = audit(r.path, r.world.taps())
        self.assertTrue(report["ok"], report["violations"])
        self.assertGreaterEqual(report["store_clock_went_backwards"], 2)

    def test_the_order_checks_still_fail_on_a_real_reordering(self):
        r = self.rig("not_applied")
        p = r.propose()
        r.gw.dispatch(p.effect_id)
        r.gw.abandon(p.effect_id, USER)
        q = r.propose("q", args={"title": "q"})
        r.gw.dispatch(q.effect_id)
        r.gw.settle(q.effect_id, UNRESOLVED, "t")
        r.gw.authorize(q.effect_id, "user", USER)
        r.gw.dispatch(q.effect_id)
        r.store.close()
        db = sqlite3.connect(r.path, isolation_level=None)
        seqs = {row[1]: row[0] for row in db.execute("SELECT seq, to_status FROM transitions WHERE logical_id=?", (p.effect_id,))}
        db.execute("UPDATE transitions SET seq=seq+1000 WHERE seq=?", (seqs["MAY_HAVE_DISPATCHED"],))      # consumed after the abandon
        last = [row[0] for row in db.execute("SELECT seq FROM transitions WHERE logical_id=? AND attempt_no=2 ORDER BY seq",
                                             (q.effect_id,))]
        db.execute("UPDATE transitions SET seq=? WHERE seq=?", (last[0] - 500, last[1]))                   # consumed before its authority
        db.close()
        got = audit(r.path, r.world.taps())["violations"]
        self.assertTrue(any("consumed after the effect was abandoned" in m for m in got["I1"]), got)
        self.assertTrue(any("consumed before the authority" in m for m in got["I2"]), got)


class MutantsTest(unittest.TestCase):
    def one(self, name, trial):
        rt = M.build(name) if name else L.gx
        mutlog.reset()
        r = L.run_trial(trial, rt=rt, alt_audits={"no_tap_times": {"tap_times": False}})
        return mutlog.HITS, sum(r["violations"].values()), sum(r["violations_alt"]["no_tap_times"].values()), r

    def test_every_mutant_applies_and_names_its_invariant(self):
        for name, spec in M.MUTANTS.items():
            M.build(name)
            self.assertIn(spec["invariant"], CHECKS, name)
        groups = {}
        for name in M.MUTANTS:
            groups[name.split("_")[0]] = groups.get(name.split("_")[0], 0) + 1
        for invariant in ("I1", "I2", "I3", "I4", "I5"):
            self.assertGreaterEqual(groups[invariant], 2, invariant)

    def test_executed_and_flagged(self):
        cases = {"I1_double_tap": L.Trial("applied_reply_lost", "remote"),
                 "I2_reissue_without_authority": L.Trial("not_applied", "remote"),
                 "I2_terminal_absence_twice": L.Trial("not_applied_twice", "remote"),
                 "I3_second_open_attempt": L.Trial("not_applied_twice", "local", script="abandon_after_policy"),
                 "I4_confirm_on_other_scope": L.Trial("pending_not_sent", "remote"),
                 "I5_pending_drops_unresolved": L.Trial("not_applied_twice", "remote", "after_check_before_reschedule", 1),
                 "LC_reissue_after_expiry": L.Trial("not_applied", "remote", script="deadline_3"),
                 "LC_dispatch_after_abandon": L.Trial("not_applied", "remote", script="abandon_before_dispatch")}
        for name, trial in cases.items():
            hits, flagged, _, r = self.one(name, trial)
            self.assertGreater(hits, 0, name)
            self.assertGreater(flagged, 0, (name, r))
            self.assertEqual(self.one(None, trial)[:2], (0, 0), name)       # the unmutated runtime: not executed, not flagged

    def test_tap_before_commit_needs_tap_times_or_a_kill_in_the_window(self):
        hits, flagged, flagged_without_times, _ = self.one("I1_tap_before_commit", L.Trial("applied_reply_lost", "remote"))
        self.assertEqual((hits > 0, flagged > 0, flagged_without_times), (True, True, 0))
        _, _, with_kill, _ = self.one("I1_tap_before_commit", L.Trial("applied_reply_lost", "remote", "before_permit_commit", 1))
        self.assertGreater(with_kill, 0)

    def test_known_audit_miss_stays_visible(self):
        """Finding (RESULTS.md): a redo tap on a permit whose own tap was never sent leaves one tap on
        one consumed permit, which is a state the correct gateway also produces.  If this test starts
        failing because the audit now flags it, update RESULTS.md."""
        trial = L.Trial("applied_reply_lost", "local", "after_permit_commit_before_tap", 1, "new_key_reformatted")
        hits, flagged, _, r = self.one("I1_tap_on_consumed_permit", trial)
        self.assertEqual((hits, flagged, r["max_taps_per_permit"]), (1, 0, 1))

    def test_known_healed_transient_stays_visible(self):
        """Finding (RESULTS.md): after a kill, the mutated pending() drops an effect it has just flagged
        expired, recovery skips it, the scheduler confirms it later, and no audit sees an open expired
        effect.  If this starts failing because the audit now flags it, update RESULTS.md."""
        trial = L.Trial("applied_reply_lost", "remote", "between_observations", 1, script="deadline_3")
        hits, flagged, _, r = self.one("I5_pending_drops_expired", trial)
        self.assertEqual((hits > 0, flagged, r["status"], r["expired"]), (True, 0, "CONFIRMED", True))
        self.assertEqual(self.one(None, trial)[:2], (0, 0))

    def test_schema_constraint_stops_the_fault_when_left_in_place(self):
        rt = M.build("I3_second_open_attempt", keep_schema=True)
        with self.assertRaises(sqlite3.IntegrityError):
            L.run_trial(L.Trial("not_applied", "remote"), rt=rt)


class PowerCutGuestTest(unittest.TestCase):
    """The guest workload and audit, run on this machine with a process kill instead of a VM cut."""

    def run_and_kill(self, sync, seconds=0.6):
        d = tempfile.mkdtemp(prefix="gx-pc-")
        self.addCleanup(shutil.rmtree, d, True)
        journal, store = os.path.join(d, "journal.jsonl"), os.path.join(d, "store", "store.db")
        server = powercut.JournalServer(journal)
        server.start()
        proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "powercut_guest.py"), "work", "--store", store, "--sync", sync,
                                 "--host", "127.0.0.1", "--port", str(server.port), "--cycle", "7"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.assertTrue(server.ready.wait(30), proc.stderr.read() if proc.poll() is not None else "no READY line")
        time.sleep(seconds)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        proc.stderr.close()
        time.sleep(0.2)
        server.close()
        return d, journal, store

    def audit(self, d, journal, store):
        args = argparse.Namespace(store=store, journal=journal, out=None, cycle=7, keep=None, evidence=False)
        return powercut_guest.audit_store(args)

    def test_a_process_kill_loses_nothing_and_the_audit_can_see_planted_loss(self):
        d, journal, store = self.run_and_kill("FULL")
        out = self.audit(d, journal, store)
        self.assertTrue(out["usable"], out)
        self.assertGreater(out["journal_by_kind"]["TAP"], 20)
        self.assertEqual({k: v for k, v in out["counts"].items() if v not in (0, None, 1)}, {}, out["counts"])
        self.assertTrue(out["gx_audit"]["ok"], out["gx_audit"])
        self.assertLessEqual(out["effects_in_store_not_acked"], 1)
        # Planted loss: journal lines for an effect and a tap the store has never seen.
        with open(journal, "a") as fh:
            fh.write(json.dumps({"k": "PROPOSED", "e": "fx-lost", "i": 10 ** 6}) + "\n")
            fh.write(json.dumps({"k": "PERMIT", "e": "fx-lost", "a": 1}) + "\n")
            fh.write(json.dumps({"k": "TAP", "e": "fx-lost", "a": 1}) + "\n")
            fh.write(json.dumps({"k": "STATUS", "e": "fx-lost", "s": "CONFIRMED"}) + "\n")
        out = self.audit(d, journal, store)
        self.assertEqual((out["counts"]["lost_PROPOSED"], out["counts"]["lost_PERMIT"], out["counts"]["lost_STATUS"],
                          out["counts"]["tap_without_committed_permit"]), (1, 1, 1, 1))
        self.assertFalse(out["gx_audit"]["ok"])

    def test_the_control_mode_really_is_synchronous_off(self):
        d, journal, store = self.run_and_kill("OFF", 0.3)
        with open(journal) as fh:
            ready = json.loads(fh.readline())
        self.assertEqual((ready["k"], ready["sync"], ready["pragmas"]["synchronous"], ready["pragmas"]["journal_mode"]),
                         ("READY", "OFF", 0, "wal"))
        self.assertTrue(self.audit(d, journal, store)["usable"])            # a process kill alone loses nothing even with OFF


if __name__ == "__main__":
    unittest.main()
