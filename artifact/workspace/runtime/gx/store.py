"""gx.store: the durable effect store.

SQLite in write-ahead-log mode with `synchronous=FULL`; on macOS an optional
`PRAGMA fullfsync=1` (F_FULLFSYNC) behind the `fullfsync` constructor flag.
Every state transition is exactly one `BEGIN IMMEDIATE ... COMMIT` transaction,
and the state machine of reframe.md Section 3.2 is enforced here: an illegal
transition raises and leaves the database unchanged.

Credit: the WAL + `synchronous=FULL` + one-`BEGIN IMMEDIATE`-transaction-per-
transition pattern and the optional `fullfsync` flag follow the earlier
GhostEffect ledger (experiments/revision-20261124/artifact/scripts/ledger.py).
Nothing is imported from it.

Tables (Section 3.1, plus what the invariants need):

    effects       one row per logical effect; identity and goal columns are immutable (trigger)
    attempts      one row per attempt; at most one open attempt per effect (partial unique index)
    permits       single-use dispatch permits; consumed is final (trigger)
    observations  every reading and every advance/refresh action, with origin and source group
    obligations   pending work for the scheduler
    authorities   the recorded authority and evidence behind native_resume and every new attempt
    transitions   append-only log of status changes
    proposals     append-only log of proposals and how the identity rule resolved them

Invariants and where they are enforced:

    I1  one dispatch per permit     consume_permit(): conditional UPDATE in the same transaction
                                    that moves the attempt to MAY_HAVE_DISPATCHED; trigger makes
                                    `consumed` final
    I2  no silent new attempt       attempts.authority NOT NULL + CHECK; a new attempt is created
                                    only by authorize_new_attempt(), which writes the authority row
    I3  one unresolved attempt      partial unique index attempts_one_open
    I4  goal fixed at preparation   trigger effects_identity_immutable; CONFIRMED requires a recorded
                                    positive reading whose origin is the recorded goal scope
    I5  never dropped               trigger effects_no_delete; pending() returns every non-CONFIRMED row
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager

SCHEMA_VERSION = "1"

PREPARED = "PREPARED"
MAY_HAVE_DISPATCHED = "MAY_HAVE_DISPATCHED"
PENDING = "PENDING"
CONFIRMED = "CONFIRMED"
UNRESOLVED = "UNRESOLVED"
REISSUE_AUTHORIZED = "REISSUE_AUTHORIZED"

STATES = (PREPARED, MAY_HAVE_DISPATCHED, PENDING, CONFIRMED, UNRESOLVED, REISSUE_AUTHORIZED)

# reframe.md Section 3.2, verbatim.
EFFECT_TRANSITIONS = {
    PREPARED: frozenset({MAY_HAVE_DISPATCHED}),
    MAY_HAVE_DISPATCHED: frozenset({PENDING, CONFIRMED, UNRESOLVED, REISSUE_AUTHORIZED}),
    PENDING: frozenset({CONFIRMED, UNRESOLVED}),
    UNRESOLVED: frozenset({PENDING, CONFIRMED, REISSUE_AUTHORIZED}),
    REISSUE_AUTHORIZED: frozenset({MAY_HAVE_DISPATCHED}),
    CONFIRMED: frozenset(),
}

# Attempt statuses.  The current attempt mirrors the effect, except that an
# attempt superseded by a new one is closed: ABSENT under `terminal_absence`,
# OVERRIDDEN under `user`.
ATTEMPT_OPEN = (PREPARED, MAY_HAVE_DISPATCHED, PENDING, UNRESOLVED)
ATTEMPT_CLOSED = (CONFIRMED, "ABSENT", "OVERRIDDEN")

AUTHORITIES_NEW_ATTEMPT = ("first", "terminal_absence", "user")
AUTHORITIES = AUTHORITIES_NEW_ATTEMPT + ("native_resume",)


class StoreError(Exception):
    code = "store_error"

    def __init__(self, message, code=None):
        super().__init__(message)
        if code:
            self.code = code


class UnknownEffect(StoreError, KeyError):
    code = "unknown_effect"


class IllegalTransition(StoreError):
    code = "illegal_transition"


class PermitError(StoreError):
    code = "permit"


class EvidenceError(StoreError):
    code = "evidence"


_Q = lambda names: ",".join("'%s'" % n for n in names)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS effects(
  logical_id TEXT PRIMARY KEY,
  task_key TEXT NOT NULL, app TEXT NOT NULL, account TEXT NOT NULL, operation TEXT NOT NULL,
  slot INTEGER NOT NULL DEFAULT 0,
  arguments TEXT NOT NULL,            -- adapter-normalised
  arguments_raw TEXT NOT NULL,        -- canonical JSON of the arguments as first proposed
  wording TEXT,
  content_hash TEXT NOT NULL,         -- finds candidates; never the identifier
  goal_scope TEXT NOT NULL,
  contract_version TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ({_Q(STATES)})),
  current_attempt INTEGER NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL,
  UNIQUE(task_key, app, account, operation, slot));
CREATE INDEX IF NOT EXISTS effects_status ON effects(status);
CREATE INDEX IF NOT EXISTS effects_content ON effects(content_hash);

CREATE TABLE IF NOT EXISTS attempts(
  logical_id TEXT NOT NULL REFERENCES effects(logical_id),
  attempt_no INTEGER NOT NULL,
  authority TEXT NOT NULL CHECK(authority IN ({_Q(AUTHORITIES_NEW_ATTEMPT)})),
  permit_id TEXT NOT NULL UNIQUE,
  t_permit_consumed REAL, t_dispatched REAL,
  status TEXT NOT NULL CHECK(status IN ({_Q(ATTEMPT_OPEN + ATTEMPT_CLOSED)})),
  created REAL NOT NULL,
  PRIMARY KEY(logical_id, attempt_no));
CREATE UNIQUE INDEX IF NOT EXISTS attempts_one_open ON attempts(logical_id)
  WHERE status IN ({_Q(ATTEMPT_OPEN)});

CREATE TABLE IF NOT EXISTS permits(
  permit_id TEXT PRIMARY KEY,
  logical_id TEXT NOT NULL, attempt_no INTEGER NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('unconsumed','consumed')),
  consumed_at REAL, created REAL NOT NULL,
  UNIQUE(logical_id, attempt_no));

CREATE TABLE IF NOT EXISTS observations(
  obs_id INTEGER PRIMARY KEY AUTOINCREMENT,
  logical_id TEXT NOT NULL, attempt_no INTEGER NOT NULL,
  action TEXT NOT NULL, effect_class TEXT NOT NULL, view TEXT,
  origin TEXT NOT NULL, captured_at REAL NOT NULL, app_epoch TEXT,
  shares_source_with TEXT NOT NULL, source_group TEXT NOT NULL, bears_on TEXT NOT NULL,
  value INTEGER CHECK(value IS NULL OR value IN (0,1)),
  meta TEXT, policy_hash TEXT, recorded_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS observations_effect ON observations(logical_id, attempt_no);

CREATE TABLE IF NOT EXISTS obligations(
  logical_id TEXT PRIMARY KEY, app TEXT NOT NULL,
  wake_on TEXT NOT NULL CHECK(wake_on IN ('event','deadline')),
  events TEXT NOT NULL DEFAULT '[]',
  next_check REAL NOT NULL, checks_done INTEGER NOT NULL DEFAULT 0, misses INTEGER NOT NULL DEFAULT 0,
  state TEXT NOT NULL CHECK(state IN ('open','closed')),
  created REAL NOT NULL, updated REAL NOT NULL);

CREATE TABLE IF NOT EXISTS authorities(
  authority_id INTEGER PRIMARY KEY AUTOINCREMENT,
  logical_id TEXT NOT NULL, attempt_no INTEGER NOT NULL,   -- the attempt the authority was granted on
  authority TEXT NOT NULL CHECK(authority IN ({_Q(AUTHORITIES)})),
  new_attempt_no INTEGER,                                   -- the attempt it created, NULL for native_resume
  evidence TEXT NOT NULL, policy_hash TEXT, t REAL NOT NULL);
CREATE INDEX IF NOT EXISTS authorities_effect ON authorities(logical_id);

CREATE TABLE IF NOT EXISTS transitions(
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  logical_id TEXT NOT NULL, attempt_no INTEGER NOT NULL,
  from_status TEXT, to_status TEXT NOT NULL, reason TEXT, evidence_obs_id INTEGER, t REAL NOT NULL);
CREATE INDEX IF NOT EXISTS transitions_effect ON transitions(logical_id);

CREATE TABLE IF NOT EXISTS proposals(
  proposal_id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_key TEXT NOT NULL, app TEXT NOT NULL, account TEXT NOT NULL, operation TEXT NOT NULL,
  slot INTEGER NOT NULL, arguments TEXT NOT NULL, arguments_raw TEXT NOT NULL, wording TEXT,
  goal_scope TEXT NOT NULL, contract_version TEXT NOT NULL,
  resolution TEXT NOT NULL, rule INTEGER NOT NULL, logical_id TEXT NOT NULL,
  candidates TEXT NOT NULL DEFAULT '[]', t REAL NOT NULL);

CREATE TRIGGER IF NOT EXISTS effects_identity_immutable
BEFORE UPDATE OF logical_id, task_key, app, account, operation, slot, arguments, arguments_raw,
                 content_hash, goal_scope, contract_version, created ON effects
BEGIN SELECT RAISE(ABORT, 'I4: identity and goal are fixed at preparation'); END;
CREATE TRIGGER IF NOT EXISTS effects_no_delete BEFORE DELETE ON effects
BEGIN SELECT RAISE(ABORT, 'I5: effects are never dropped'); END;
CREATE TRIGGER IF NOT EXISTS permits_consumed_final BEFORE UPDATE ON permits WHEN OLD.state = 'consumed'
BEGIN SELECT RAISE(ABORT, 'I1: a consumed permit is final'); END;
CREATE TRIGGER IF NOT EXISTS permits_no_delete BEFORE DELETE ON permits
BEGIN SELECT RAISE(ABORT, 'I1: permits are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS attempts_fixed BEFORE UPDATE OF logical_id, attempt_no, authority, permit_id ON attempts
BEGIN SELECT RAISE(ABORT, 'I2: the authority of an attempt is fixed'); END;
CREATE TRIGGER IF NOT EXISTS attempts_no_delete BEFORE DELETE ON attempts
BEGIN SELECT RAISE(ABORT, 'I2: attempts are never deleted'); END;
"""


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def content_hash(app: str, account: str, operation: str, arguments_norm: str) -> str:
    """Candidate index for identity rule 2.  A hint, never the identifier."""
    return hashlib.sha256("\x1f".join((app, account, operation, arguments_norm)).encode("utf-8")).hexdigest()


def effect_view(row) -> dict:
    """The effect dictionary handed to adapters and callers."""
    d = dict(row)
    d["effect_id"] = d["logical_id"]
    d["arguments_normalised"] = d["arguments"]
    d["arguments"] = json.loads(d.pop("arguments_raw"))
    d["attempt"] = d["current_attempt"]
    return d


class Store:
    def __init__(self, path, fullfsync: bool = False, clock=time.time, timeout: float = 30.0):
        self.path = str(path)
        self.clock = clock
        self.fullfsync = bool(fullfsync)
        self.db = sqlite3.connect(self.path, isolation_level=None, timeout=timeout)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        if self.fullfsync and sys.platform == "darwin":
            # F_FULLFSYNC: ask the drive to flush its cache.  Off by default (slow).
            self.db.execute("PRAGMA fullfsync=1")
            self.db.execute("PRAGMA checkpoint_fullfsync=1")
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            with self._txn() as db:
                for statement in _split_statements(SCHEMA):
                    db.execute(statement)
                row = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                if row is None:
                    db.execute("INSERT INTO meta VALUES('schema_version', ?)", (SCHEMA_VERSION,))
                elif row[0] != SCHEMA_VERSION:
                    raise StoreError("store schema %s, runtime expects %s" % (row[0], SCHEMA_VERSION))
        except BaseException:
            self.db.close()          # e.g. existing rows violate an index the schema requires
            raise

    # ------------------------------------------------------------------ infrastructure
    @contextmanager
    def _txn(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                try:
                    self.db.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
            raise

    def _now(self) -> float:
        return float(self.clock())

    def pragmas(self) -> dict:
        one = lambda q: self.db.execute(q).fetchone()[0]
        return {"journal_mode": one("PRAGMA journal_mode"), "synchronous": one("PRAGMA synchronous"),
                "fullfsync": one("PRAGMA fullfsync"), "sqlite_version": sqlite3.sqlite_version}

    def close(self):
        self.db.close()

    def checkpoint(self):
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def db_bytes(self) -> int:
        return sum(os.path.getsize(p) for p in (self.path, self.path + "-wal") if os.path.exists(p))

    @staticmethod
    def _effect_row(db, effect_id):
        row = db.execute("SELECT * FROM effects WHERE logical_id=?", (effect_id,)).fetchone()
        if row is None:
            raise UnknownEffect("no effect %r" % (effect_id,))
        return row

    @staticmethod
    def _log(db, effect_id, attempt_no, from_status, to_status, reason, now, evidence_obs_id=None):
        db.execute("INSERT INTO transitions(logical_id, attempt_no, from_status, to_status, reason, evidence_obs_id, t) "
                   "VALUES(?,?,?,?,?,?,?)", (effect_id, attempt_no, from_status, to_status, reason, evidence_obs_id, now))

    @staticmethod
    def _new_attempt(db, effect_id, attempt_no, authority, now):
        permit_id = "pm-" + uuid.uuid4().hex
        db.execute("INSERT INTO permits(permit_id, logical_id, attempt_no, state, consumed_at, created) "
                   "VALUES(?,?,?,'unconsumed',NULL,?)", (permit_id, effect_id, attempt_no, now))
        db.execute("INSERT INTO attempts(logical_id, attempt_no, authority, permit_id, status, created) "
                   "VALUES(?,?,?,?,?,?)", (effect_id, attempt_no, authority, permit_id, PREPARED, now))
        return permit_id

    def _create_effect(self, db, p, authority, now):
        effect_id = "fx-" + uuid.uuid4().hex[:20]
        db.execute(
            "INSERT INTO effects(logical_id, task_key, app, account, operation, slot, arguments, arguments_raw, wording, "
            "content_hash, goal_scope, contract_version, status, current_attempt, created, updated) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (effect_id, p["task_key"], p["app"], p["account"], p["operation"], p["slot"], p["arguments"],
             p["arguments_raw"], p["wording"], content_hash(p["app"], p["account"], p["operation"], p["arguments"]),
             p["goal_scope"], p["contract_version"], PREPARED, 1, now, now))
        self._new_attempt(db, effect_id, 1, authority, now)
        self._log(db, effect_id, 1, None, PREPARED, "prepared:" + authority, now)
        return effect_id

    # ------------------------------------------------------------------ identity (Section 4)
    def propose(self, *, task_key, app, account, operation, slot, arguments_norm, arguments_raw, wording,
                goal_scope, contract_version, rule2: bool = True) -> dict:
        """Resolve a proposal to a logical effect in one transaction.

        Rule 1: same (task_key, app, account, operation, slot) is that effect.
        Rule 2: otherwise, equal app, account, operation and normalised
                arguments to an effect that is not CONFIRMED: suspected same.
        Rule 3: otherwise a new effect, PREPARED, with attempt 1 under
                authority `first` and one unconsumed permit.
        """
        now = self._now()
        p = dict(task_key=str(task_key), app=str(app), account=str(account), operation=str(operation), slot=int(slot),
                 arguments=str(arguments_norm), arguments_raw=arguments_raw, wording=wording,
                 goal_scope=str(goal_scope), contract_version=str(contract_version))
        with self._txn() as db:
            row = db.execute("SELECT * FROM effects WHERE task_key=? AND app=? AND account=? AND operation=? AND slot=?",
                             (p["task_key"], p["app"], p["account"], p["operation"], p["slot"])).fetchone()
            candidates = []
            if row is not None:
                resolution, rule, effect_id = "same_effect", 1, row["logical_id"]
            else:
                if rule2:
                    candidates = [r["logical_id"] for r in db.execute(
                        "SELECT logical_id FROM effects WHERE content_hash=? AND app=? AND account=? AND operation=? "
                        "AND arguments=? AND status<>? ORDER BY created, rowid",
                        (content_hash(p["app"], p["account"], p["operation"], p["arguments"]), p["app"], p["account"],
                         p["operation"], p["arguments"], CONFIRMED))]
                if candidates:
                    resolution, rule, effect_id = "suspected_same", 2, candidates[0]
                else:
                    resolution, rule = "new", 3
                    effect_id = self._create_effect(db, p, "first", now)
            cur = db.execute(
                "INSERT INTO proposals(task_key, app, account, operation, slot, arguments, arguments_raw, wording, "
                "goal_scope, contract_version, resolution, rule, logical_id, candidates, t) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (p["task_key"], p["app"], p["account"], p["operation"], p["slot"], p["arguments"], p["arguments_raw"],
                 p["wording"], p["goal_scope"], p["contract_version"], resolution, rule, effect_id,
                 canonical_json(candidates), now))
            effect = effect_view(self._effect_row(db, effect_id))
        return {"resolution": resolution, "rule": rule, "effect": effect, "candidates": candidates,
                "proposal_id": cur.lastrowid}

    def split_suspected(self, proposal_id: int, evidence: dict, pre_commit=None) -> dict:
        """`user` override of rule 2: the user says the suspected proposal is a
        distinct effect.  Creates that effect with attempt 1 under authority
        `user` and records the evidence.  One transaction."""
        if not isinstance(evidence, dict) or evidence.get("user_accepted") is not True:
            raise EvidenceError("the user authority needs evidence {'user_accepted': True, ...}", "user_acceptance_missing")
        now = self._now()
        with self._txn() as db:
            prop = db.execute("SELECT * FROM proposals WHERE proposal_id=?", (proposal_id,)).fetchone()
            if prop is None:
                raise StoreError("no proposal %r" % (proposal_id,), "unknown_proposal")
            if prop["resolution"] != "suspected_same":
                raise IllegalTransition("proposal %r was resolved as %s, not suspected_same"
                                        % (proposal_id, prop["resolution"]), "not_suspected")
            p = {k: prop[k] for k in ("task_key", "app", "account", "operation", "slot", "arguments", "arguments_raw",
                                      "wording", "goal_scope", "contract_version")}
            effect_id = self._create_effect(db, p, "user", now)
            record = dict(evidence, suspected_same_as=prop["logical_id"], proposal_id=proposal_id)
            db.execute("INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t) "
                       "VALUES(?,?,?,?,?,?,?)", (effect_id, 1, "user", 1, canonical_json(record), None, now))
            db.execute("UPDATE proposals SET resolution='user_distinct', logical_id=? WHERE proposal_id=?",
                       (effect_id, proposal_id))
            if pre_commit:
                pre_commit()
            effect = effect_view(self._effect_row(db, effect_id))
        return effect

    # ------------------------------------------------------------------ dispatch (I1, I2, I3)
    def consume_permit(self, effect_id: str, pre_commit=None) -> dict:
        """The dispatch transaction: consume the single-use permit and move the
        attempt (and effect) to MAY_HAVE_DISPATCHED.  The caller taps only
        after this returns, i.e. after the commit."""
        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            if MAY_HAVE_DISPATCHED not in EFFECT_TRANSITIONS[eff["status"]]:
                raise IllegalTransition("dispatch is not allowed from %s" % eff["status"], "status_" + eff["status"].lower())
            open_attempts = db.execute("SELECT * FROM attempts WHERE logical_id=? AND status IN (%s)" % _Q(ATTEMPT_OPEN),
                                       (effect_id,)).fetchall()
            if len(open_attempts) != 1:                                   # I3
                raise IllegalTransition("I3: %d open attempts" % len(open_attempts), "open_attempts")
            att = open_attempts[0]
            if att["attempt_no"] != eff["current_attempt"] or att["status"] != PREPARED:
                raise IllegalTransition("current attempt is %s" % att["status"], "attempt_not_prepared")
            if att["authority"] not in AUTHORITIES_NEW_ATTEMPT:           # I2
                raise IllegalTransition("I2: attempt without authority", "no_authority")
            if att["authority"] != "first":
                on_record = db.execute("SELECT 1 FROM authorities WHERE logical_id=? AND authority=? AND new_attempt_no=?",
                                       (effect_id, att["authority"], att["attempt_no"])).fetchone()
                if on_record is None:
                    raise IllegalTransition("I2: authority %s is not on record" % att["authority"], "no_authority")
            consumed = db.execute("UPDATE permits SET state='consumed', consumed_at=? "
                                  "WHERE permit_id=? AND logical_id=? AND attempt_no=? AND state='unconsumed'",
                                  (now, att["permit_id"], effect_id, att["attempt_no"])).rowcount
            if consumed != 1:                                             # I1
                raise PermitError("I1: permit %s is not available" % att["permit_id"], "permit_consumed")
            db.execute("UPDATE attempts SET status=?, t_permit_consumed=? WHERE logical_id=? AND attempt_no=?",
                       (MAY_HAVE_DISPATCHED, now, effect_id, att["attempt_no"]))
            db.execute("UPDATE effects SET status=?, updated=? WHERE logical_id=?", (MAY_HAVE_DISPATCHED, now, effect_id))
            self._log(db, effect_id, att["attempt_no"], eff["status"], MAY_HAVE_DISPATCHED, "permit_consumed", now)
            db.execute("INSERT INTO obligations(logical_id, app, wake_on, events, next_check, checks_done, misses, state, created, updated) "
                       "VALUES(?,?,'deadline','[]',?,0,0,'open',?,?) "
                       "ON CONFLICT(logical_id) DO UPDATE SET state='open', next_check=excluded.next_check, updated=excluded.updated",
                       (effect_id, eff["app"], now, now, now))
            if pre_commit:
                pre_commit()
            effect = effect_view(self._effect_row(db, effect_id))
        return {"effect": effect, "attempt_no": att["attempt_no"], "permit_id": att["permit_id"],
                "authority": att["authority"]}

    def mark_dispatched(self, effect_id: str, attempt_no: int) -> None:
        """Record that the adapter's tap call returned.  Bookkeeping only: the
        state stays MAY_HAVE_DISPATCHED whether or not this row is written."""
        with self._txn() as db:
            db.execute("UPDATE attempts SET t_dispatched=? WHERE logical_id=? AND attempt_no=? AND t_dispatched IS NULL",
                       (self._now(), effect_id, attempt_no))

    # ------------------------------------------------------------------ observations
    def record_observation(self, effect_id, *, action, effect_class, origin, value, captured_at, view=None,
                           app_epoch=None, shares_source_with=(), source_group=None, bears_on=(), meta=None,
                           policy_hash=None) -> int:
        if value is not None and value not in (0, 1):
            raise ValueError("an observation value is 1, 0 or None")
        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            cur = db.execute(
                "INSERT INTO observations(logical_id, attempt_no, action, effect_class, view, origin, captured_at, app_epoch, "
                "shares_source_with, source_group, bears_on, value, meta, policy_hash, recorded_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (effect_id, eff["current_attempt"], action, effect_class, view or action, origin or "",
                 float(captured_at), None if app_epoch is None else str(app_epoch),
                 canonical_json(list(shares_source_with)), source_group or action, canonical_json(list(bears_on)),
                 None if value is None else int(value), canonical_json(meta or {}), policy_hash, now))
        return cur.lastrowid

    def observations(self, effect_id, attempt_no=None, readings_only=False) -> list:
        sql, args = "SELECT * FROM observations WHERE logical_id=?", [effect_id]
        if attempt_no is not None:
            sql, args = sql + " AND attempt_no=?", args + [attempt_no]
        if readings_only:
            sql += " AND effect_class='expose'"
        rows = []
        for r in self.db.execute(sql + " ORDER BY obs_id", args):
            d = dict(r)
            d["shares_source_with"] = json.loads(d["shares_source_with"])
            d["bears_on"] = json.loads(d["bears_on"])
            d["meta"] = json.loads(d["meta"] or "{}")
            rows.append(d)
        return rows

    def last_reading(self, effect_id, attempt_no, action):
        rows = [o for o in self.observations(effect_id, attempt_no, readings_only=True) if o["action"] == action]
        return rows[-1] if rows else None

    # ------------------------------------------------------------------ status (Section 3.2, I4)
    def set_status(self, effect_id: str, to_status: str, reason: str = "", evidence_obs_id=None, pre_commit=None) -> bool:
        """Move the effect and its current attempt to PENDING, CONFIRMED or
        UNRESOLVED.  Returns False (and writes nothing) when already there."""
        if to_status not in (PENDING, CONFIRMED, UNRESOLVED):
            raise IllegalTransition("set_status handles PENDING, CONFIRMED and UNRESOLVED; dispatch and "
                                    "authorisation have their own transitions", "wrong_method")
        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            if eff["status"] == to_status:
                return False
            if to_status not in EFFECT_TRANSITIONS[eff["status"]]:
                raise IllegalTransition("%s -> %s is not a transition" % (eff["status"], to_status))
            if to_status == CONFIRMED:
                self._check_goal_evidence(db, eff, evidence_obs_id)
            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?",
                       (to_status, effect_id, eff["current_attempt"]))
            db.execute("UPDATE effects SET status=?, updated=? WHERE logical_id=?", (to_status, now, effect_id))
            self._log(db, effect_id, eff["current_attempt"], eff["status"], to_status, reason, now, evidence_obs_id)
            if to_status == CONFIRMED:
                db.execute("UPDATE obligations SET state='closed', updated=? WHERE logical_id=?", (now, effect_id))
            if pre_commit:
                pre_commit()
        return True

    @staticmethod
    def _check_goal_evidence(db, eff, evidence_obs_id):
        """I4: completion is judged against the goal recorded at preparation."""
        if evidence_obs_id is None:
            raise EvidenceError("I4: CONFIRMED needs a recorded reading for goal %r" % eff["goal_scope"], "no_goal_evidence")
        obs = db.execute("SELECT * FROM observations WHERE obs_id=?", (evidence_obs_id,)).fetchone()
        if obs is None or obs["logical_id"] != eff["logical_id"]:
            raise EvidenceError("I4: the reading does not belong to this effect", "foreign_evidence")
        if obs["effect_class"] != "expose" or obs["value"] != 1:
            raise EvidenceError("I4: the reading is not a positive observation", "not_positive")
        if obs["origin"] != eff["goal_scope"] or eff["goal_scope"] not in json.loads(obs["bears_on"]):
            raise EvidenceError("I4: a %r reading cannot confirm the recorded goal %r" % (obs["origin"], eff["goal_scope"]),
                                "wrong_goal_scope")

    # ------------------------------------------------------------------ authorities (Section 3.3, I2)
    def authorize_native_resume(self, effect_id: str, evidence: dict, policy_hash=None, pre_commit=None) -> dict:
        """Record `native_resume`: the app holds the original operation and
        will retry inside its own contract.  No attempt, no permit."""
        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            status, attempt_no = eff["status"], eff["current_attempt"]
            if status not in (MAY_HAVE_DISPATCHED, UNRESOLVED, PENDING):
                raise IllegalTransition("native_resume is not allowed from %s" % status, "status_" + status.lower())
            ok = isinstance(evidence, dict) and evidence.get("native_pending") is True
            for obs_id in (evidence.get("observation_ids") or ()) if isinstance(evidence, dict) else ():
                obs = db.execute("SELECT * FROM observations WHERE obs_id=?", (obs_id,)).fetchone()
                if (obs is not None and obs["logical_id"] == effect_id and obs["attempt_no"] == attempt_no
                        and obs["effect_class"] == "expose" and obs["value"] == 1 and obs["origin"] in ("pending", "local")):
                    ok = True
            if not ok:
                raise EvidenceError("native_resume needs evidence that the app holds the original operation",
                                    "no_pending_evidence")
            cur = db.execute("INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t) "
                             "VALUES(?,?,?,NULL,?,?,?)", (effect_id, attempt_no, "native_resume", canonical_json(evidence),
                                                         policy_hash, now))
            changed = status != PENDING
            if changed:
                db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?", (PENDING, effect_id, attempt_no))
                db.execute("UPDATE effects SET status=?, updated=? WHERE logical_id=?", (PENDING, now, effect_id))
                self._log(db, effect_id, attempt_no, status, PENDING, "native_resume", now)
            if pre_commit:
                pre_commit()
        return {"authority_id": cur.lastrowid, "attempt_no": attempt_no, "status_changed": changed}

    def authorize_new_attempt(self, effect_id: str, authority: str, evidence: dict, policy_hash=None,
                              pre_commit=None) -> dict:
        """`terminal_absence` or `user`: close the current attempt, create the
        next attempt with one unconsumed permit, move the effect to
        REISSUE_AUTHORIZED and write the authority row.  One transaction."""
        if authority not in ("terminal_absence", "user"):
            raise ValueError("authorize_new_attempt takes terminal_absence or user")
        if not isinstance(evidence, dict):
            raise EvidenceError("evidence must be a dict", "no_evidence")
        now = self._now()
        with self._txn() as db:
            eff = self._effect_row(db, effect_id)
            status, attempt_no = eff["status"], eff["current_attempt"]
            if status in (PREPARED, REISSUE_AUTHORIZED):
                raise IllegalTransition("an unconsumed permit already exists (%s)" % status, "permit_unconsumed")
            if status == CONFIRMED:
                raise IllegalTransition("the effect is CONFIRMED", "status_confirmed")
            record = dict(evidence)
            via_unresolved = False
            if authority == "terminal_absence":
                if status == PENDING:
                    raise IllegalTransition("PENDING -> REISSUE_AUTHORIZED is not a transition", "status_pending")
                if not policy_hash:
                    raise EvidenceError("terminal_absence needs the hash of the frozen policy", "no_policy_hash")
                if db.execute("SELECT 1 FROM attempts WHERE logical_id=? AND authority='terminal_absence'",
                              (effect_id,)).fetchone():
                    raise EvidenceError("the single controller reissue is already used", "reissue_already_used")
                if db.execute("SELECT 1 FROM authorities WHERE logical_id=? AND attempt_no=? AND authority='native_resume'",
                              (effect_id, attempt_no)).fetchone():
                    raise EvidenceError("native_resume is on record for this attempt", "native_resume_on_record")
                obs_ids = list(evidence.get("observation_ids") or ())
                if not obs_ids:
                    raise EvidenceError("terminal_absence needs absent readings; an empty screen, a timeout or a "
                                        "force-stop is not one", "no_absence_readings")
                groups = set()
                for obs_id in obs_ids:
                    obs = db.execute("SELECT * FROM observations WHERE obs_id=?", (obs_id,)).fetchone()
                    if (obs is None or obs["logical_id"] != effect_id or obs["attempt_no"] != attempt_no
                            or obs["effect_class"] != "expose" or obs["value"] != 0):
                        raise EvidenceError("reading %r is not an absent reading of this attempt" % (obs_id,),
                                            "not_absence_evidence")
                    groups.add(obs["source_group"])
                if db.execute("SELECT 1 FROM observations WHERE logical_id=? AND attempt_no=? AND effect_class='expose' "
                              "AND value=1", (effect_id, attempt_no)).fetchone():
                    raise EvidenceError("a positive reading is on record for this attempt", "positive_evidence_on_record")
                record["independent_sources"] = len(groups)
                closed = "ABSENT"
            else:
                if evidence.get("user_accepted") is not True:
                    raise EvidenceError("the user authority needs evidence {'user_accepted': True, ...}",
                                        "user_acceptance_missing")
                via_unresolved = status == PENDING
                closed = "OVERRIDDEN"
            if via_unresolved:                       # PENDING -> UNRESOLVED -> REISSUE_AUTHORIZED, both logged
                self._log(db, effect_id, attempt_no, PENDING, UNRESOLVED, "user_override", now)
                status = UNRESOLVED
            if REISSUE_AUTHORIZED not in EFFECT_TRANSITIONS[status]:
                raise IllegalTransition("%s -> REISSUE_AUTHORIZED is not a transition" % status)
            new_no = attempt_no + 1
            db.execute("UPDATE attempts SET status=? WHERE logical_id=? AND attempt_no=?", (closed, effect_id, attempt_no))
            permit_id = self._new_attempt(db, effect_id, new_no, authority, now)
            cur = db.execute("INSERT INTO authorities(logical_id, attempt_no, authority, new_attempt_no, evidence, policy_hash, t) "
                             "VALUES(?,?,?,?,?,?,?)", (effect_id, attempt_no, authority, new_no, canonical_json(record),
                                                       policy_hash, now))
            db.execute("UPDATE effects SET status=?, current_attempt=?, updated=? WHERE logical_id=?",
                       (REISSUE_AUTHORIZED, new_no, now, effect_id))
            self._log(db, effect_id, new_no, status, REISSUE_AUTHORIZED, authority, now)
            if pre_commit:
                pre_commit()
        return {"authority_id": cur.lastrowid, "attempt_no": new_no, "permit_id": permit_id}

    # ------------------------------------------------------------------ reads
    def get_effect(self, effect_id: str) -> dict:
        return effect_view(self._effect_row(self.db, effect_id))

    def effects(self) -> list:
        return [effect_view(r) for r in self.db.execute("SELECT * FROM effects ORDER BY created, rowid")]

    def pending(self) -> list:
        """I5: every effect that is not CONFIRMED, straight from the effects table."""
        return [effect_view(r) for r in self.db.execute(
            "SELECT * FROM effects WHERE status<>? ORDER BY created, rowid", (CONFIRMED,))]

    def attempts(self, effect_id: str) -> list:
        return [dict(r) for r in self.db.execute("SELECT * FROM attempts WHERE logical_id=? ORDER BY attempt_no", (effect_id,))]

    def permit(self, permit_id: str):
        row = self.db.execute("SELECT * FROM permits WHERE permit_id=?", (permit_id,)).fetchone()
        return dict(row) if row else None

    def authorities(self, effect_id: str, attempt_no=None, authority=None) -> list:
        rows = []
        for r in self.db.execute("SELECT * FROM authorities WHERE logical_id=? ORDER BY authority_id", (effect_id,)):
            d = dict(r)
            d["evidence"] = json.loads(d["evidence"])
            if (attempt_no is None or d["attempt_no"] == attempt_no) and (authority is None or d["authority"] == authority):
                rows.append(d)
        return rows

    def transitions(self, effect_id: str) -> list:
        return [dict(r) for r in self.db.execute("SELECT * FROM transitions WHERE logical_id=? ORDER BY seq", (effect_id,))]

    def proposals(self, effect_id=None) -> list:
        if effect_id is None:
            return [dict(r) for r in self.db.execute("SELECT * FROM proposals ORDER BY proposal_id")]
        return [dict(r) for r in self.db.execute("SELECT * FROM proposals WHERE logical_id=? ORDER BY proposal_id", (effect_id,))]

    # ------------------------------------------------------------------ obligations
    def obligations(self, state="open") -> list:
        rows = []
        for r in self.db.execute("SELECT o.*, e.status AS effect_status FROM obligations o JOIN effects e USING(logical_id) "
                                 "WHERE o.state=? ORDER BY o.next_check, o.logical_id", (state,)):
            d = dict(r)
            d["events"] = json.loads(d["events"])
            rows.append(d)
        return rows

    def update_obligation(self, effect_id: str, *, next_check: float, wake_on: str = "deadline", events=(),
                          checks_inc: int = 1, misses=None) -> None:
        """Reschedule an open obligation (scheduler bookkeeping, one transaction)."""
        now = self._now()
        with self._txn() as db:
            db.execute("UPDATE obligations SET next_check=?, wake_on=?, events=?, checks_done=checks_done+?, "
                       "misses=COALESCE(?, misses), updated=? WHERE logical_id=? AND state='open'",
                       (float(next_check), wake_on, canonical_json(list(events)), int(checks_inc), misses, now, effect_id))


def _split_statements(script: str) -> list:
    """Split a schema script into statements, keeping CREATE TRIGGER ... END; whole."""
    out, buf, in_trigger = [], [], False
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.upper().startswith("CREATE TRIGGER"):
            in_trigger = True
        if in_trigger:
            if stripped.upper().endswith("END;"):
                out.append("\n".join(buf)); buf, in_trigger = [], False
        elif stripped.endswith(";"):
            out.append("\n".join(buf)); buf = []
    if buf:
        out.append("\n".join(buf))
    return out
