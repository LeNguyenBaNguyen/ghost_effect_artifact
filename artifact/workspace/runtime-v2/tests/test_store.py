import sqlite3
import sys
import unittest

from _util import RigCase

from gx import (CONFIRMED, MAY_HAVE_DISPATCHED, PENDING, PREPARED, REISSUE_AUTHORIZED, UNRESOLVED, EvidenceError,
                IllegalTransition, PermitError, Store, UnknownEffect)
from gx.store import EFFECT_TRANSITIONS, STATES

SPEC = {  # reframe.md Section 3.2, typed again here on purpose
    PREPARED: {MAY_HAVE_DISPATCHED},
    MAY_HAVE_DISPATCHED: {PENDING, CONFIRMED, UNRESOLVED, REISSUE_AUTHORIZED},
    PENDING: {CONFIRMED, UNRESOLVED},
    UNRESOLVED: {PENDING, CONFIRMED, REISSUE_AUTHORIZED},
    REISSUE_AUTHORIZED: {MAY_HAVE_DISPATCHED},
    CONFIRMED: set(),
}
USER = {"user_accepted": True, "by": "test"}


class StoreTest(RigCase):
    def drive(self, r, state, goal="local"):
        """Put a fresh effect into `state` using only legal transitions."""
        p = r.propose(task="t-%s-%d" % (state, len(r.store.effects())), goal=goal,
                      args={"title": "x %s %d" % (state, len(r.store.effects()))})
        eid, s = p.effect_id, r.store
        if state == PREPARED:
            return eid
        s.consume_permit(eid)
        if state == MAY_HAVE_DISPATCHED:
            return eid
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

    def attempt_transition(self, r, eid, to):
        s = r.store
        if to == MAY_HAVE_DISPATCHED:
            s.consume_permit(eid)
        elif to == REISSUE_AUTHORIZED:
            s.authorize_new_attempt(eid, "user", USER)
        elif to == CONFIRMED:
            s.set_status(eid, CONFIRMED, "t", self.positive(r, eid))
        elif to == PREPARED:
            raise IllegalTransition("nothing leads back to PREPARED")
        else:
            s.set_status(eid, to, "t")

    def test_pragmas(self):
        r = self.rig()
        p = r.store.pragmas()
        self.assertEqual(p["journal_mode"], "wal")
        self.assertEqual(p["synchronous"], 2)          # FULL
        self.assertEqual(p["fullfsync"], 0)
        s2 = Store(r.path, fullfsync=True)
        self.addCleanup(s2.close)
        self.assertEqual(s2.pragmas()["fullfsync"], 1 if sys.platform == "darwin" else s2.pragmas()["fullfsync"])
        self.assertEqual(s2.pragmas()["synchronous"], 2)

    def test_state_machine_is_the_specified_one(self):
        self.assertEqual({k: set(v) for k, v in EFFECT_TRANSITIONS.items()}, SPEC)

    def test_every_transition_pair(self):
        """All 36 (from, to) pairs: the store allows exactly the specified ones."""
        r = self.rig()
        checked = 0
        for src in STATES:
            for dst in STATES:
                if src == dst:
                    continue
                eid = self.drive(r, src)
                allowed = dst in SPEC[src]
                # user authority from PENDING is the documented two-step PENDING -> UNRESOLVED -> REISSUE_AUTHORIZED
                if (src, dst) == (PENDING, REISSUE_AUTHORIZED):
                    self.attempt_transition(r, eid, dst)
                    log = [(t["from_status"], t["to_status"]) for t in r.store.transitions(eid)][-2:]
                    self.assertEqual(log, [(PENDING, UNRESOLVED), (UNRESOLVED, REISSUE_AUTHORIZED)])
                    checked += 1
                    continue
                if allowed:
                    self.attempt_transition(r, eid, dst)
                    self.assertEqual(r.store.get_effect(eid)["status"], dst, (src, dst))
                else:
                    with self.assertRaises((IllegalTransition, PermitError), msg=(src, dst)):
                        self.attempt_transition(r, eid, dst)
                    self.assertEqual(r.store.get_effect(eid)["status"], src, (src, dst))
                checked += 1
        self.assertEqual(checked, 30)

    def test_terminal_absence_cannot_leave_pending(self):
        r = self.rig()
        eid = self.drive(r, PENDING)
        with self.assertRaises(IllegalTransition):
            r.store.authorize_new_attempt(eid, "terminal_absence", {"observation_ids": [1]}, policy_hash="h")

    def test_permit_is_single_use(self):
        r = self.rig()
        eid = self.drive(r, PREPARED)
        info = r.store.consume_permit(eid)
        self.assertEqual(r.store.permit(info["permit_id"])["state"], "consumed")
        with self.assertRaises(IllegalTransition):
            r.store.consume_permit(eid)
        with self.assertRaises(sqlite3.IntegrityError):          # consumed is final, even for raw SQL
            r.store.db.execute("UPDATE permits SET state='unconsumed' WHERE permit_id=?", (info["permit_id"],))
        with self.assertRaises(sqlite3.IntegrityError):
            r.store.db.execute("DELETE FROM permits")

    def test_permit_and_status_commit_together(self):
        r = self.rig()
        eid = self.drive(r, PREPARED)

        class Boom(BaseException):
            pass

        def boom():
            raise Boom()
        with self.assertRaises(Boom):
            r.store.consume_permit(eid, pre_commit=boom)
        e = r.store.get_effect(eid)
        a = r.store.attempts(eid)[0]
        self.assertEqual((e["status"], a["status"], r.store.permit(a["permit_id"])["state"]),
                         (PREPARED, PREPARED, "unconsumed"))
        r.store.consume_permit(eid)
        a = r.store.attempts(eid)[0]
        self.assertEqual((r.store.get_effect(eid)["status"], a["status"], r.store.permit(a["permit_id"])["state"]),
                         (MAY_HAVE_DISPATCHED, MAY_HAVE_DISPATCHED, "consumed"))
        self.assertIsNotNone(a["t_permit_consumed"])

    def test_identity_and_goal_are_immutable_and_effects_are_never_deleted(self):
        r = self.rig()
        eid = self.drive(r, MAY_HAVE_DISPATCHED)
        for column in ("goal_scope", "arguments", "task_key", "contract_version", "operation"):
            with self.assertRaises(sqlite3.IntegrityError, msg=column):
                r.store.db.execute("UPDATE effects SET %s='x' WHERE logical_id=?" % column, (eid,))
        with self.assertRaises(sqlite3.IntegrityError):
            r.store.db.execute("DELETE FROM effects WHERE logical_id=?", (eid,))
        with self.assertRaises(sqlite3.IntegrityError):
            r.store.db.execute("UPDATE attempts SET authority='user' WHERE logical_id=?", (eid,))

    def test_at_most_one_open_attempt_in_the_schema(self):
        r = self.rig()
        eid = self.drive(r, MAY_HAVE_DISPATCHED)
        with self.assertRaises(sqlite3.IntegrityError):
            r.store.db.execute("INSERT INTO attempts(logical_id, attempt_no, authority, permit_id, status, created) "
                               "VALUES(?,2,'user','pm-x','PREPARED',0)", (eid,))
        with self.assertRaises(sqlite3.IntegrityError):          # an attempt needs an authority
            r.store.db.execute("INSERT INTO attempts(logical_id, attempt_no, authority, permit_id, status, created) "
                               "VALUES(?,3,NULL,'pm-y','ABSENT',0)", (eid,))

    def test_confirm_needs_a_positive_reading_for_the_recorded_goal(self):
        r = self.rig()
        eid = self.drive(r, MAY_HAVE_DISPATCHED, goal="remote")
        other = self.drive(r, MAY_HAVE_DISPATCHED, goal="remote")
        s = r.store
        with self.assertRaises(EvidenceError):
            s.set_status(eid, CONFIRMED, "no evidence")
        local = s.record_observation(eid, action="search_view", effect_class="expose", origin="local", value=1,
                                     captured_at=0, bears_on=("local",))
        absent = s.record_observation(eid, action="readback_view", effect_class="expose", origin="remote", value=0,
                                      captured_at=0, bears_on=("remote",))
        foreign = s.record_observation(other, action="readback_view", effect_class="expose", origin="remote", value=1,
                                       captured_at=0, bears_on=("remote",))
        undeclared = s.record_observation(eid, action="odd_view", effect_class="expose", origin="remote", value=1,
                                          captured_at=0, bears_on=("local",))
        for obs in (local, absent, foreign, undeclared, 9999):
            with self.assertRaises(EvidenceError, msg=obs):
                s.set_status(eid, CONFIRMED, "bad", obs)
        self.assertEqual(s.get_effect(eid)["status"], MAY_HAVE_DISPATCHED)
        good = s.record_observation(eid, action="readback_view", effect_class="expose", origin="remote", value=1,
                                    captured_at=0, bears_on=("remote",))
        self.assertTrue(s.set_status(eid, CONFIRMED, "ok", good))
        self.assertFalse(s.set_status(eid, CONFIRMED, "again", good))      # idempotent, writes nothing
        self.assertEqual(s.pending(), [e for e in s.pending() if e["effect_id"] != eid])

    def test_terminal_absence_evidence(self):
        r = self.rig()
        s = r.store
        eid = self.drive(r, MAY_HAVE_DISPATCHED, goal="remote")
        obs = lambda value, action="readback_view": s.record_observation(
            eid, action=action, effect_class="expose", origin="remote", value=value, captured_at=0, bears_on=("remote",),
            source_group=action)
        for evidence in ({}, {"reason": "timeout"}, {"reason": "force_stop", "observation_ids": []}):
            with self.assertRaises(EvidenceError, msg=evidence):
                s.authorize_new_attempt(eid, "terminal_absence", evidence, policy_hash="h")
        unavailable = obs(None)                                   # an empty screen is not absence
        with self.assertRaises(EvidenceError):
            s.authorize_new_attempt(eid, "terminal_absence", {"observation_ids": [unavailable]}, policy_hash="h")
        zero = obs(0)
        with self.assertRaises(EvidenceError):                    # the frozen policy must be named
            s.authorize_new_attempt(eid, "terminal_absence", {"observation_ids": [zero]}, policy_hash=None)
        out = s.authorize_new_attempt(eid, "terminal_absence", {"observation_ids": [zero, obs(0, "search_view")]}, policy_hash="h")
        self.assertEqual(out["attempt_no"], 2)
        self.assertEqual(s.get_effect(eid)["status"], REISSUE_AUTHORIZED)
        self.assertEqual([a["status"] for a in s.attempts(eid)], ["ABSENT", PREPARED])
        self.assertEqual(s.authorities(eid)[-1]["evidence"]["independent_sources"], 2)
        s.consume_permit(eid)
        again = obs(0)
        with self.assertRaises(EvidenceError) as ctx:             # one controller reissue, ever
            s.authorize_new_attempt(eid, "terminal_absence", {"observation_ids": [again]}, policy_hash="h")
        self.assertEqual(ctx.exception.code, "reissue_already_used")

    def test_positive_reading_or_native_resume_blocks_terminal_absence(self):
        r = self.rig()
        s = r.store
        a = self.drive(r, MAY_HAVE_DISPATCHED, goal="remote")
        zero = s.record_observation(a, action="readback_view", effect_class="expose", origin="remote", value=0,
                                    captured_at=0, bears_on=("remote",))
        s.record_observation(a, action="search_view", effect_class="expose", origin="local", value=1, captured_at=0,
                             bears_on=("local",))
        with self.assertRaises(EvidenceError) as ctx:
            s.authorize_new_attempt(a, "terminal_absence", {"observation_ids": [zero]}, policy_hash="h")
        self.assertEqual(ctx.exception.code, "positive_evidence_on_record")
        b = self.drive(r, MAY_HAVE_DISPATCHED, goal="remote")
        zero = s.record_observation(b, action="readback_view", effect_class="expose", origin="remote", value=0,
                                    captured_at=0, bears_on=("remote",))
        s.authorize_native_resume(b, {"native_pending": True})
        s.set_status(b, UNRESOLVED, "t")
        with self.assertRaises(EvidenceError) as ctx:
            s.authorize_new_attempt(b, "terminal_absence", {"observation_ids": [zero]}, policy_hash="h")
        self.assertEqual(ctx.exception.code, "native_resume_on_record")

    def test_native_resume_creates_no_attempt_and_no_permit(self):
        r = self.rig()
        s = r.store
        eid = self.drive(r, MAY_HAVE_DISPATCHED)
        with self.assertRaises(EvidenceError):
            s.authorize_native_resume(eid, {"native_pending": False})
        permits = s.db.execute("SELECT COUNT(*) FROM permits").fetchone()[0]
        s.authorize_native_resume(eid, {"native_pending": True})
        self.assertEqual(s.get_effect(eid)["status"], PENDING)
        self.assertEqual(len(s.attempts(eid)), 1)
        self.assertEqual(s.db.execute("SELECT COUNT(*) FROM permits").fetchone()[0], permits)
        self.assertEqual(s.authorities(eid)[0]["new_attempt_no"], None)

    def test_user_authority_needs_acceptance(self):
        r = self.rig()
        eid = self.drive(r, UNRESOLVED)
        with self.assertRaises(EvidenceError):
            r.store.authorize_new_attempt(eid, "user", {"note": "looks fine"})
        out = r.store.authorize_new_attempt(eid, "user", USER)
        self.assertEqual([a["authority"] for a in r.store.attempts(eid)], ["first", "user"])
        self.assertEqual([a["status"] for a in r.store.attempts(eid)], ["OVERRIDDEN", PREPARED])
        self.assertEqual(r.store.permit(out["permit_id"])["state"], "unconsumed")

    def test_reopen_returns_every_unresolved_effect(self):
        r = self.rig()
        ids = {state: self.drive(r, state) for state in STATES}
        r.restart()
        pending = {e["effect_id"]: e["status"] for e in r.gw.pending()}
        self.assertEqual(pending, {ids[s]: s for s in STATES if s != CONFIRMED})
        with self.assertRaises(UnknownEffect):
            r.store.get_effect("fx-nope")


if __name__ == "__main__":
    unittest.main()
