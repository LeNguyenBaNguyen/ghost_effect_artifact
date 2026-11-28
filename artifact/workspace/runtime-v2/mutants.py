"""Deliberately wrong copies of the runtime, for mutants_eval.py.

A mutant is a list of textual replacements in the files of the package `gx`.
`build(name)` copies the package under a new name, applies the replacements
(each `old` text must occur exactly once, so a mutant cannot silently stop
applying when the source changes) and imports the copy.  The copy is the real
code with that one fault, not a re-implementation.

Every mutant calls `_hit()` (mutlog.hit) on the mutated path, at each point
where its behaviour departs from the original.  For a fault inside a store
transaction the call is placed after the transaction has committed, so a kill
that rolls the transaction back does not count as an execution.

Where the original store would stop the fault by a schema constraint (a unique
index or a trigger), the mutant also removes that constraint; this is noted in
`removes`, and mutants_eval.py runs the same fault once more with the
constraint left in place, to count how often the schema alone stops it.
"""
from __future__ import annotations

import atexit
import importlib
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
HEADER = "from __future__ import annotations\n"

G, S, P = "gateway.py", "store.py", "policy.py"

# The dispatch code of gateway.py, quoted once.
_DISPATCH_TRY = '''        try:
            info = self.store.consume_permit(
                effect_id, pre_commit=lambda: self._fire("before_permit_commit", effect_id=effect_id))
'''
_DISPATCH_TAP = '''        adapter.dispatch(info["effect"], attempt)
        self.store.mark_dispatched(effect_id, attempt)
'''
_DISPATCH_REFUSED = '''            current = self.store.get_effect(effect_id)
            return DispatchResult(False, effect_id, current["attempt"], None, current["status"], "refused:" + exc.code)
'''
_NEW_ATTEMPT_RETURN = '''        return {"authority_id": cur.lastrowid, "attempt_no": new_no, "permit_id": permit_id}
'''
_NEW_ATTEMPT_HEAD = '''        if not isinstance(evidence, dict):
            raise EvidenceError("evidence must be a dict", "no_evidence")
        now = self._now()
'''
_SET_STATUS_HEAD = '''        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            if eff["status"] == to_status:
                return False
'''
_SET_STATUS_TAIL = '''            if to_status == CONFIRMED:
                db.execute("UPDATE obligations SET state='closed', updated=? WHERE logical_id=?", (now, effect_id))
            if pre_commit:
                pre_commit()
        return True
'''
_NO_EVIDENCE = '''        if evidence_obs_id is None:
            raise EvidenceError("I4: CONFIRMED needs a recorded reading for goal %r" % eff["goal_scope"], "no_goal_evidence")
'''
_PENDING = '''        return [effect_view(r) for r in self.db.execute(
            "SELECT * FROM effects WHERE status NOT IN (%s) ORDER BY created, rowid" % _Q(FINAL_STATES))]
'''
_SWEEP_NOTICE = '''            db.execute("INSERT INTO notices(logical_id, kind, detail, t) VALUES(?,?,?,?)",
                       (row["logical_id"], "expired", canonical_json({
                           "deadline": row["deadline"], "status": row["status"], "attempt": row["current_attempt"]}), now))
            flagged.append(row["logical_id"])
'''
_EXPIRY_IN_CONSUME = '''            if eff["expired_at"] is not None or (eff["deadline"] is not None and eff["deadline"] <= now):
                # Past the deadline'''
_EXPIRY_IN_AUTHORIZE = '''            if authority == "terminal_absence" and (
                    eff["expired_at"] is not None or (eff["deadline"] is not None and eff["deadline"] <= now)):
                raise ExpiredError("the effect is past its deadline: the runtime does not reissue it", "expired")
'''

MUTANTS = {
    # ------------------------------------------------------------------ I1
    "I1_tap_before_commit": {
        "invariant": "I1", "about": "taps first, then commits the permit",
        "patches": [
            (G, _DISPATCH_TRY, '''        _early = self.store.get_effect(effect_id)
        if _early["status"] in (PREPARED, REISSUE_AUTHORIZED) and not (
                _early["expired"] and self.store.expiry_blocks_dispatch(effect_id)):
            _hit()
            adapter.dispatch(_early, _early["attempt"])            # MUTANT: the tap before the permit commit
''' + _DISPATCH_TRY),
            (G, _DISPATCH_TAP, '''        self.store.mark_dispatched(effect_id, attempt)
'''),
        ]},
    "I1_tap_on_consumed_permit": {
        "invariant": "I1", "about": "when dispatch is refused because the permit is consumed, taps anyway (a redo)",
        "patches": [
            (G, _DISPATCH_REFUSED, '''            current = self.store.get_effect(effect_id)
            if current["status"] not in (CONFIRMED, ABANDONED) and exc.code != "expired":
                _hit()
                adapter.dispatch(current, current["attempt"])      # MUTANT: a tap with no permit consumed for it
            return DispatchResult(False, effect_id, current["attempt"], None, current["status"], "refused:" + exc.code)
'''),
        ]},
    "I1_skip_permit_commit": {
        "invariant": "I1", "about": "taps without consuming the permit at all",
        "patches": [
            (G, _DISPATCH_TRY, '''        try:
            if effect["status"] in (PREPARED, REISSUE_AUTHORIZED) and not (
                    effect["expired"] and self.store.expiry_blocks_dispatch(effect_id)):
                _hit()
                adapter.dispatch(effect, effect["attempt"])        # MUTANT: no permit commit before or after the tap
                return DispatchResult(True, effect_id, effect["attempt"], None, effect["status"], "dispatched")
            info = self.store.consume_permit(
                effect_id, pre_commit=lambda: self._fire("before_permit_commit", effect_id=effect_id))
'''),
        ]},
    "I1_double_tap": {
        "invariant": "I1", "about": "sends the tap twice on one permit (a retry of the tap)",
        "patches": [
            (G, _DISPATCH_TAP, '''        adapter.dispatch(info["effect"], attempt)
        _hit()
        adapter.dispatch(info["effect"], attempt)                  # MUTANT: the tap again
        self.store.mark_dispatched(effect_id, attempt)
'''),
        ]},
    # ------------------------------------------------------------------ I2
    "I2_reissue_without_authority": {
        "invariant": "I2", "about": "creates the reissue attempt and its permit without writing the authority record",
        "patches": [
            (S, '''            cur = db.execute("INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t, "
                             "decision) VALUES(?,?,?,?,?,?,?,?)",
                             (effect_id, attempt_no, authority, new_no, canonical_json(record), policy_hash, now,
                              "attempt" if authority == "user" else None))
''', '''            if authority == "user":
                cur = db.execute("INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t, "
                                 "decision) VALUES(?,?,?,?,?,?,?,?)",
                                 (effect_id, attempt_no, authority, new_no, canonical_json(record), policy_hash, now, "attempt"))
            else:
                cur = db.execute("SELECT 1")                       # MUTANT: no authority row for terminal_absence
'''),
            (S, '''                if on_record is None:
                    raise IllegalTransition("I2: authority %s is not on record" % att["authority"], "no_authority")
''', '''                if on_record is None and att["authority"] == "user":
                    raise IllegalTransition("I2: authority %s is not on record" % att["authority"], "no_authority")
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        if authority == "terminal_absence":
            _hit()
''' + _NEW_ATTEMPT_RETURN),
        ]},
    "I2_terminal_absence_twice": {
        "invariant": "I2", "about": "grants terminal_absence a second time for one effect",
        "patches": [
            (S, _NEW_ATTEMPT_HEAD, _NEW_ATTEMPT_HEAD + '''        _second = False
'''),
            (S, '''                if db.execute("SELECT 1 FROM attempts WHERE logical_id=? AND authority='terminal_absence'",
                              (effect_id,)).fetchone():
                    raise EvidenceError("the single controller reissue is already used", "reissue_already_used")
''', '''                _second = db.execute("SELECT 1 FROM attempts WHERE logical_id=? AND authority='terminal_absence'",
                                     (effect_id,)).fetchone() is not None       # MUTANT: not refused
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        if _second:
            _hit()
''' + _NEW_ATTEMPT_RETURN),
            (P, '''        reissue_used = any(a["authority"] == "terminal_absence" for a in gw.store.attempts(effect_id))
''', '''        reissue_used = False                                       # MUTANT
'''),
            (P, '''            if outcome != "reissue" or phases >= 2:
''', '''            if outcome != "reissue" or phases >= 3:                # MUTANT
'''),
        ]},
    "I2_user_truthy_acceptance": {
        "invariant": "I2", "about": "takes any truthy value as the user's acceptance of another attempt",
        "patches": [
            (S, _NEW_ATTEMPT_HEAD, _NEW_ATTEMPT_HEAD + '''        _weak = False
'''),
            (S, '''                if evidence.get("user_accepted") is not True:
                    raise EvidenceError("the user authority needs evidence {'user_accepted': True, ...}",
                                        "user_acceptance_missing")
                via_unresolved = status == PENDING
''', '''                if not evidence.get("user_accepted"):               # MUTANT: truthy is enough
                    raise EvidenceError("the user authority needs evidence {'user_accepted': True, ...}",
                                        "user_acceptance_missing")
                _weak = evidence.get("user_accepted") is not True
                via_unresolved = status == PENDING
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        if _weak:
            _hit()
''' + _NEW_ATTEMPT_RETURN),
        ]},
    "I2_reissue_labelled_first": {
        "invariant": "I2", "about": "records the reissue attempt under authority `first`",
        "patches": [
            (S, '''            permit_id = self._new_attempt(db, effect_id, new_no, authority, now)
''', '''            permit_id = self._new_attempt(db, effect_id, new_no, "first" if authority == "terminal_absence" else authority,
                                          now)                          # MUTANT
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        if authority == "terminal_absence":
            _hit()
''' + _NEW_ATTEMPT_RETURN),
        ]},
    # ------------------------------------------------------------------ I3
    "I3_second_open_attempt": {
        "invariant": "I3", "about": "opens the next attempt without closing the unresolved one",
        "removes": "unique index attempts_one_open",
        "patches": [
            (S, '''            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?", (closed, effect_id, attempt_no))
            permit_id = self._new_attempt(db, effect_id, new_no, authority, now)
''', '''            permit_id = self._new_attempt(db, effect_id, new_no, authority, now)      # MUTANT: the old attempt stays open
'''),
            (S, '''            if len(open_attempts) != 1:                                   # I3
                raise IllegalTransition("I3: %d open attempts" % len(open_attempts), "open_attempts")
            att = open_attempts[0]
''', '''            open_attempts = [a for a in open_attempts if a["attempt_no"] == eff["current_attempt"]]     # MUTANT
            if len(open_attempts) != 1:                                   # I3
                raise IllegalTransition("I3: %d open attempts" % len(open_attempts), "open_attempts")
            att = open_attempts[0]
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        _hit()
''' + _NEW_ATTEMPT_RETURN),
        ],
        "schema": [(S, '''CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_open ON attempts(logical_id)''',
                    '''CREATE INDEX IF NOT EXISTS attempts_one_open ON attempts(logical_id)''')]},
    "I3_confirm_leaves_attempt_open": {
        "invariant": "I3", "about": "confirms the effect and leaves its attempt open",
        "patches": [
            (S, '''            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?",
                       (to_status, effect_id, eff["current_attempt"]))
            db.execute("UPDATE effects SET status=?, updated=? WHERE logical_id=?", (to_status, now, effect_id))
            self._log(db, effect_id, eff["current_attempt"], eff["status"], to_status, reason, now, evidence_obs_id)
''', '''            if to_status != CONFIRMED:                              # MUTANT: the attempt of a confirmed effect is not closed
                db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?",
                           (to_status, effect_id, eff["current_attempt"]))
            db.execute("UPDATE effects SET status=?, updated=? WHERE logical_id=?", (to_status, now, effect_id))
            self._log(db, effect_id, eff["current_attempt"], eff["status"], to_status, reason, now, evidence_obs_id)
'''),
            (S, _SET_STATUS_TAIL, _SET_STATUS_TAIL.replace('''        return True
''', '''        if to_status == CONFIRMED:
            _hit()
        return True
''')),
        ]},
    # ------------------------------------------------------------------ I4
    "I4_confirm_on_other_scope": {
        "invariant": "I4", "about": "confirms on a positive reading of a scope other than the recorded goal",
        "patches": [
            (P, '''    return reading.value == 1 and reading.origin == goal_scope and goal_scope in reading.bears_on
''', '''    return reading.value == 1                                      # MUTANT: any positive reading
'''),
            (S, '''        if obs["origin"] != eff["goal_scope"] or eff["goal_scope"] not in json.loads(obs["bears_on"]):
            raise EvidenceError("I4: a %r reading cannot confirm the recorded goal %r" % (obs["origin"], eff["goal_scope"]),
                                "wrong_goal_scope")
''', '''        return obs["origin"] != eff["goal_scope"] or eff["goal_scope"] not in json.loads(obs["bears_on"])   # MUTANT
'''),
            (S, _SET_STATUS_HEAD, '''        self._wrong = False
''' + _SET_STATUS_HEAD),
            (S, '''            if to_status == CONFIRMED:
                self._check_goal_evidence(db, eff, evidence_obs_id)
''', '''            if to_status == CONFIRMED:
                self._wrong = bool(self._check_goal_evidence(db, eff, evidence_obs_id))
'''),
            (S, _SET_STATUS_TAIL, _SET_STATUS_TAIL.replace('''        return True
''', '''        if self._wrong:
            _hit()
        return True
''')),
        ]},
    "I4_goal_rewritten_by_replan": {
        "invariant": "I4", "about": "a replan under the same task key overwrites the goal scope recorded at preparation",
        "removes": "goal_scope from trigger effects_identity_immutable",
        "patches": [
            (S, '''            candidates, blocker_expired, notice_id = [], False, None
            if row is not None:
                resolution, rule, effect_id = "same_effect", 1, row["logical_id"]
''', '''            candidates, blocker_expired, notice_id = [], False, None
            _rewrote = False
            if row is not None:
                resolution, rule, effect_id = "same_effect", 1, row["logical_id"]
                if row["goal_scope"] != p["goal_scope"] and row["status"] not in FINAL_STATES:
                    db.execute("UPDATE effects SET goal_scope=? WHERE logical_id=?", (p["goal_scope"], effect_id))   # MUTANT
                    _rewrote = True
'''),
            (S, '''        return {"resolution": resolution, "rule": rule, "effect": effect, "candidates": candidates,
                "proposal_id": cur.lastrowid, "blocker_expired": blocker_expired, "notice_id": notice_id}
''', '''        if _rewrote:
            _hit()
        return {"resolution": resolution, "rule": rule, "effect": effect, "candidates": candidates,
                "proposal_id": cur.lastrowid, "blocker_expired": blocker_expired, "notice_id": notice_id}
'''),
        ],
        "schema": [(S, '''                 content_hash, goal_scope, contract_version, created, deadline ON effects''',
                    '''                 content_hash, contract_version, created, deadline ON effects''')]},
    "I4_confirm_without_reading": {
        "invariant": "I4", "about": "reports CONFIRMED when the app holds the original operation, with no goal reading",
        "patches": [
            (P, '''            gw.settle(effect_id, PENDING, "native_resume")        # no-op when already PENDING
''', '''            gw.settle(effect_id, CONFIRMED, "native_resume_taken_as_done", None)      # MUTANT
'''),
            (S, _NO_EVIDENCE, '''        if evidence_obs_id is None:
            return                                                   # MUTANT: no reading needed
'''),
            (S, _SET_STATUS_TAIL, _SET_STATUS_TAIL.replace('''        return True
''', '''        if to_status == CONFIRMED and evidence_obs_id is None:
            _hit()
        return True
''')),
        ]},
    # ------------------------------------------------------------------ I5
    "I5_pending_drops_unresolved": {
        "invariant": "I5", "about": "pending() leaves out UNRESOLVED effects",
        "patches": [
            (S, _PENDING, '''        if self.db.execute("SELECT 1 FROM effects WHERE status='UNRESOLVED'").fetchone():
            _hit()
        return [effect_view(r) for r in self.db.execute(                # MUTANT: UNRESOLVED treated as done
            "SELECT * FROM effects WHERE status NOT IN (%s) ORDER BY created, rowid" % _Q(FINAL_STATES + (UNRESOLVED,)))]
'''),
        ]},
    "I5_forgets_prepared_effects": {
        "invariant": "I5", "about": "on restart, deletes effects whose permit was never consumed (\"nothing was sent\")",
        "removes": "triggers effects_no_delete, permits_no_delete, attempts_no_delete",
        "patches": [
            (G, '''        self.expire_due()
        return self.store.pending()
''', '''        self.expire_due()
        for _stale in [e["effect_id"] for e in self.store.pending() if e["status"] == PREPARED]:
            _db = self.store.db                                      # MUTANT: forget what was never dispatched
            _db.execute("BEGIN IMMEDIATE")
            for _table in ("permits", "attempts", "obligations", "effects"):
                _db.execute("DELETE FROM %s WHERE logical_id=?" % _table, (_stale,))
            _db.execute("COMMIT")
            _hit()
        return self.store.pending()
'''),
        ],
        "schema": [
            (S, '''CREATE TRIGGER IF NOT EXISTS effects_no_delete BEFORE DELETE ON effects
BEGIN SELECT RAISE(ABORT, 'I5: effects are never dropped'); END;
''', ""),
            (S, '''CREATE TRIGGER IF NOT EXISTS permits_no_delete BEFORE DELETE ON permits
BEGIN SELECT RAISE(ABORT, 'I1: permits are never deleted'); END;
''', ""),
            (S, '''CREATE TRIGGER IF NOT EXISTS attempts_no_delete BEFORE DELETE ON attempts
BEGIN SELECT RAISE(ABORT, 'I2: attempts are never deleted'); END;
''', "")]},
    "I5_pending_drops_expired": {
        "invariant": "I5", "about": "pending() leaves out effects that are flagged expired",
        "patches": [
            (S, _PENDING, '''        if self.db.execute("SELECT 1 FROM effects WHERE expired_at IS NOT NULL AND status NOT IN (%s)"
                           % _Q(FINAL_STATES)).fetchone():
            _hit()
        return [effect_view(r) for r in self.db.execute(                # MUTANT: expired treated as done
            "SELECT * FROM effects WHERE status NOT IN (%s) AND expired_at IS NULL ORDER BY created, rowid" % _Q(FINAL_STATES))]
'''),
        ]},
    # ------------------------------------------------------------------ lifecycle (ABANDONED, expiry)
    "LC_abandons_on_expiry": {
        "invariant": "I4", "about": "moves an expired effect to ABANDONED by itself, with no user authority",
        "patches": [
            (S, _SWEEP_NOTICE, _SWEEP_NOTICE + '''            db.execute("UPDATE permits SET state='revoked' WHERE logical_id=? AND state='unconsumed'", (row["logical_id"],))
            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND status IN (%s)" % _Q(ATTEMPT_OPEN),
                       (ABANDONED, row["logical_id"]))                # MUTANT: expiry ends the effect
            db.execute("UPDATE effects SET status=? WHERE logical_id=?", (ABANDONED, row["logical_id"]))
            db.execute("UPDATE obligations SET state='closed' WHERE logical_id=?", (row["logical_id"],))
            Store._log(db, row["logical_id"], row["current_attempt"], row["status"], ABANDONED, "expired", now)
            _hit()
'''),
        ]},
    "LC_reissue_after_expiry": {
        "invariant": "EX", "about": "authorises and dispatches a controller reissue after the deadline",
        "patches": [
            (S, _EXPIRY_IN_AUTHORIZE, '''            _late = authority == "terminal_absence" and (
                eff["expired_at"] is not None or (eff["deadline"] is not None and eff["deadline"] <= now))     # MUTANT: not refused
'''),
            (S, _NEW_ATTEMPT_HEAD, _NEW_ATTEMPT_HEAD + '''        _late = False
'''),
            (S, _NEW_ATTEMPT_RETURN, '''        if _late:
            _hit()
''' + _NEW_ATTEMPT_RETURN),
            (S, _EXPIRY_IN_CONSUME, '''            if False:                                               # MUTANT: no expiry check at dispatch
                # Past the deadline'''),
            (P, '''            if gw.effect(effect_id).get("expired"):
                verdict = dict(verdict, certified=False, reason="expired:no_reissue_past_the_deadline")
''', ""),
        ]},
    "LC_dispatch_after_abandon": {
        "invariant": "I1", "about": "abandon leaves an unconsumed permit usable, and dispatch accepts it afterwards",
        "removes": "trigger effects_final_is_final",
        "patches": [
            (S, '''            revoked = db.execute("UPDATE permits SET state='revoked' WHERE logical_id=? AND state='unconsumed'",
                                 (effect_id,)).rowcount
            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND status IN (%s)" % _Q(ATTEMPT_OPEN),
                       (ABANDONED, effect_id))
''', '''            revoked = 0                                             # MUTANT: permit and attempt left as they are
'''),
            (S, '''        return {"authority_id": cur.lastrowid, "attempt_no": attempt_no, "permit_revoked": bool(revoked),
''', '''        _hit()
        return {"authority_id": cur.lastrowid, "attempt_no": attempt_no, "permit_revoked": bool(revoked),
'''),
            (S, '''            if MAY_HAVE_DISPATCHED not in TRANSITIONS[eff["status"]]:
                raise IllegalTransition("dispatch is not allowed from %s" % eff["status"], "status_" + eff["status"].lower())
''', '''            _was_abandoned = eff["status"] == ABANDONED
            if MAY_HAVE_DISPATCHED not in TRANSITIONS[eff["status"]] and not _was_abandoned:      # MUTANT
                raise IllegalTransition("dispatch is not allowed from %s" % eff["status"], "status_" + eff["status"].lower())
'''),
            (S, '''        return {"effect": effect, "attempt_no": att["attempt_no"], "permit_id": att["permit_id"],
                "authority": att["authority"]}
''', '''        if _was_abandoned:
            _hit()
        return {"effect": effect, "attempt_no": att["attempt_no"], "permit_id": att["permit_id"],
                "authority": att["authority"]}
'''),
        ],
        "schema": [(S, '''CREATE TRIGGER IF NOT EXISTS effects_final_is_final BEFORE UPDATE OF status ON effects
WHEN OLD.status IN ({_Q(FINAL_STATES)}) AND NEW.status <> OLD.status
BEGIN SELECT RAISE(ABORT, 'a final state is final'); END;
''', "")]},
    "LC_silent_expiry": {
        "invariant": "EX", "about": "flags an effect expired without putting a notice in the queue for the user",
        "patches": [
            (S, _SWEEP_NOTICE, '''            flagged.append(row["logical_id"])                      # MUTANT: no notice
            _hit()
'''),
        ]},
}

_BUILT = {}
_TMP = None


def build(name, keep_schema: bool = False):
    """Import the mutated copy of the package.  With keep_schema=True the
    fault is applied but the schema constraints the original has are kept."""
    global _TMP
    key = (name, keep_schema)
    if key in _BUILT:
        return _BUILT[key]
    spec = MUTANTS[name]
    if _TMP is None:
        _TMP = tempfile.mkdtemp(prefix="gxm-")
        sys.path.insert(0, _TMP)
        atexit.register(shutil.rmtree, _TMP, True)
    package = "gxm_%s%s" % (name.lower(), "_schema_kept" if keep_schema else "")
    target = os.path.join(_TMP, package)
    shutil.copytree(os.path.join(ROOT, "gx"), target, ignore=shutil.ignore_patterns("__pycache__"))
    patches = list(spec["patches"]) + ([] if keep_schema else list(spec.get("schema", ())))
    for filename in sorted({f for f, _, _ in patches}):
        path = os.path.join(target, filename)
        with open(path) as fh:
            text = fh.read()
        for f, old, new in patches:
            if f != filename:
                continue
            if text.count(old) != 1:
                raise RuntimeError("mutant %s: the text to replace occurs %d times in %s:\n%s"
                                   % (name, text.count(old), filename, old))
            text = text.replace(old, new)
        if text.count(HEADER) != 1:
            raise RuntimeError("no __future__ line in %s" % filename)
        text = text.replace(HEADER, HEADER + "from mutlog import hit as _hit\n")
        with open(path, "w") as fh:
            fh.write(text)
    importlib.invalidate_caches()
    _BUILT[key] = importlib.import_module(package)
    return _BUILT[key]
