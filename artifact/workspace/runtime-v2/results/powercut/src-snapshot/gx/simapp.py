"""gx.simapp: a simulated app and server.  A TEST DOUBLE.

This module exists so that the store, gateway, policy interpreter, scheduler
and certification code can be exercised deterministically and killed at every
transition without a device.  It is not a model of any real app, its timings
are invented, and nothing measured against it is evidence about Etar, DAVx5,
Element, K-9 or any other application.  Results obtained with it show that the
runtime logic does what it says under the simulated conditions, and nothing
more.

What is simulated:

  * a local store (the app's own database) and a list UI cache that is a
    snapshot of it; `list_view` and `stale_cache_view` both read the cache, so
    they share one source; `search_view` queries the local store directly;
  * an app-held pending operation (outbox) with an idempotent native resend:
    `trigger_sync` resends with the SAME request id and the server deduplicates;
  * a server that may commit a request and lose the reply;
  * a remote read-back view that shows a server item only `readback_lag_s`
    after the commit;
  * optionally, the original request committing late, after negative readings;
  * a commit tap sent again through the screen (a controller reissue) is a NEW
    request with a new request id: if the original also applied, the server
    holds two instances.  That is the duplicate the runtime must prevent.

World modes describe what happens to the tap of a faulted attempt (by default
attempt 1 only; later attempts apply cleanly; `fault_taps` instead faults the
n-th tap the world receives):

    applied_reply_lost   server commits, the reply is lost, the app keeps the operation pending
    not_applied          the tap has no effect anywhere
    applies_late         nothing is visible; the request commits `late_delay_s` later
    pending_not_sent     the app queues the operation; nothing reached the server yet
    clean                the tap applies everywhere at once

The world keeps its own virtual clock (`now`, `sleep`) and lives in a SQLite
file so that it survives the death of a controller process, as a device would.
Views are content-addressed: two effects with identical content cannot be told
apart by a presence reading (see RESULTS.md, identical-content case).
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager

from .adapter import ActionSpec, Observation, default_normalise

MODES = ("applied_reply_lost", "not_applied", "applies_late", "pending_not_sent", "clean")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS taps(seq INTEGER PRIMARY KEY AUTOINCREMENT, effect_id TEXT, attempt INTEGER,
                                content TEXT, request_id TEXT, t REAL);
CREATE TABLE IF NOT EXISTS local_items(id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT, request_id TEXT,
                                       synced INTEGER, t REAL);
CREATE TABLE IF NOT EXISTS cache_items(content TEXT);
CREATE TABLE IF NOT EXISTS pending_ops(request_id TEXT PRIMARY KEY, content TEXT, state TEXT, t REAL);
CREATE TABLE IF NOT EXISTS server_items(id INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT UNIQUE,
                                        content TEXT, committed_t REAL);
CREATE TABLE IF NOT EXISTS scheduled(id INTEGER PRIMARY KEY AUTOINCREMENT, due_t REAL, kind TEXT, payload TEXT,
                                     done INTEGER DEFAULT 0);
"""


class SimWorld:
    def __init__(self, path=None, mode: str = "applied_reply_lost", *, fault_attempts=(1,), fault_taps=(),
                 late_delay_s: float = 6.0,
                 readback_lag_s: float = 5.0, sync_duration_s: float = 1.0, stale_cache: bool = False,
                 native_pending_observable: bool = True, start_time: float = 1000.0, events=None, app: str = "simapp"):
        if mode not in MODES:
            raise ValueError("unknown world mode %r" % (mode,))
        existing = path is not None and os.path.exists(path)
        self.path = path
        self.events = events
        self.db = sqlite3.connect(path or ":memory:", isolation_level=None, timeout=30)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")   # the "device": must survive process death, not power loss
        for statement in _SCHEMA.strip().split(";\n"):
            if statement.strip():
                self.db.execute(statement)
        if existing and self._get("params") is not None:
            self.params = self._get("params")
        else:
            self.params = dict(mode=mode, fault_attempts=list(fault_attempts), fault_taps=list(fault_taps),
                               late_delay_s=late_delay_s,
                               readback_lag_s=readback_lag_s, sync_duration_s=sync_duration_s, stale_cache=stale_cache,
                               native_pending_observable=native_pending_observable, app=app)
            with self._txn():
                self._set("params", self.params)
                for key, value in (("now", float(start_time)), ("connectivity", True), ("app_epoch", 0),
                                   ("local_epoch", 0), ("cache_epoch", 0), ("pending_epoch", 0), ("resends", 0),
                                   ("sync_taps", 0)):
                    self._set(key, value)
        self._now = float(self._get("now"))

    @classmethod
    def open(cls, path, events=None) -> "SimWorld":
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        return cls(path, events=events)

    # ------------------------------------------------------------------ plumbing
    @contextmanager
    def _txn(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def _get(self, key):
        row = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return None if row is None else json.loads(row[0])

    def _set(self, key, value):
        self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))

    def _bump(self, key):
        self._set(key, self._get(key) + 1)

    def _raise(self, name):
        if self.events is not None:
            self.events.raise_event(name, app=self.params["app"])

    def close(self):
        self.db.close()

    @property
    def mode(self):
        return self.params["mode"]

    # ------------------------------------------------------------------ virtual time
    def now(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        """Advance virtual time and run whatever became due (late commits, sync completions)."""
        if seconds < 0:
            raise ValueError("negative sleep")
        raised = []
        with self._txn():
            self._now += float(seconds)
            self._set("now", self._now)
            due = self.db.execute("SELECT id, due_t, kind, payload FROM scheduled WHERE done=0 AND due_t<=? ORDER BY due_t, id",
                                  (self._now,)).fetchall()
            for sid, due_t, kind, payload in due:
                payload = json.loads(payload)
                if kind == "late_commit":
                    self._server_commit(payload["request_id"], payload["content"], due_t)
                    self._local_add(payload["content"], payload["request_id"], 1, due_t)
                elif kind == "sync_done":
                    for rid in payload["request_ids"]:
                        self.db.execute("UPDATE pending_ops SET state='done' WHERE request_id=?", (rid,))
                        self.db.execute("UPDATE local_items SET synced=1 WHERE request_id=?", (rid,))
                    self._bump("pending_epoch")
                    raised.append("sync_finished")
                self.db.execute("UPDATE scheduled SET done=1 WHERE id=?", (sid,))
        for name in raised:
            self._raise(name)

    # ------------------------------------------------------------------ app and server internals
    def _server_commit(self, request_id, content, t):
        # Idempotent on the request id: a native resend of the same request is deduplicated.
        self.db.execute("INSERT OR IGNORE INTO server_items(request_id, content, committed_t) VALUES(?,?,?)",
                        (request_id, content, t))

    def _local_add(self, content, request_id, synced, t):
        self.db.execute("INSERT INTO local_items(content, request_id, synced, t) VALUES(?,?,?,?)",
                        (content, request_id, synced, t))
        self._bump("local_epoch")
        if not self.params["stale_cache"]:
            self._refresh_cache()

    def _refresh_cache(self):
        before = self.db.execute("SELECT COUNT(*) FROM cache_items").fetchone()[0]
        self.db.execute("DELETE FROM cache_items")
        self.db.execute("INSERT INTO cache_items SELECT DISTINCT content FROM local_items")
        after = self.db.execute("SELECT COUNT(*) FROM cache_items").fetchone()[0]
        if after != before:                    # items are only ever added, so the count identifies the content
            self._bump("cache_epoch")

    # ------------------------------------------------------------------ actions on the world
    def tap(self, effect_id: str, attempt: int, content: str) -> str:
        """The commit tap.  Each tap is a new request with a new request id."""
        with self._txn():
            seq = self.db.execute("INSERT INTO taps(effect_id, attempt, content, request_id, t) VALUES(?,?,?,?,?)",
                                  (effect_id, int(attempt), content, "", self._now)).lastrowid
            rid = "rq-%d" % seq
            self.db.execute("UPDATE taps SET request_id=? WHERE seq=?", (rid, seq))
            faulted = int(attempt) in self.params["fault_attempts"] or seq in self.params["fault_taps"]
            mode = self.mode if faulted else "clean"
            if mode == "clean":
                self._local_add(content, rid, 1, self._now)
                self._server_commit(rid, content, self._now)
            elif mode == "applied_reply_lost":
                self._local_add(content, rid, 0, self._now)
                self.db.execute("INSERT INTO pending_ops VALUES(?,?,'pending',?)", (rid, content, self._now))
                self._bump("pending_epoch")
                self._server_commit(rid, content, self._now)          # committed; the reply never arrives
            elif mode == "pending_not_sent":
                self._local_add(content, rid, 0, self._now)
                self.db.execute("INSERT INTO pending_ops VALUES(?,?,'pending',?)", (rid, content, self._now))
                self._bump("pending_epoch")
            elif mode == "applies_late":
                self.db.execute("INSERT INTO scheduled(due_t, kind, payload) VALUES(?,?,?)",
                                (self._now + self.params["late_delay_s"], "late_commit",
                                 json.dumps({"request_id": rid, "content": content})))
            # not_applied: nothing
        return rid

    def trigger_sync(self) -> int:
        """The app's own sync: resend every pending operation with its original request id."""
        with self._txn():
            self._bump("sync_taps")
            if not self._get("connectivity"):
                return 0
            ops = self.db.execute("SELECT request_id, content FROM pending_ops WHERE state='pending'").fetchall()
            for rid, content in ops:
                self._server_commit(rid, content, self._now)
                self._bump("resends")
            self.db.execute("INSERT INTO scheduled(due_t, kind, payload) VALUES(?,?,?)",
                            (self._now + self.params["sync_duration_s"], "sync_done",
                             json.dumps({"request_ids": [rid for rid, _ in ops]})))
        return len(ops)

    def refresh_cache(self) -> None:
        with self._txn():
            self._refresh_cache()

    def relaunch_app(self) -> None:
        with self._txn():
            self._refresh_cache()
            self._bump("app_epoch")
        self._raise("app_relaunched")

    def set_connectivity(self, up: bool) -> None:
        with self._txn():
            was = self._get("connectivity")
            self._set("connectivity", bool(up))
        if up and not was:
            self._raise("connectivity_restored")
            self.trigger_sync()

    # ------------------------------------------------------------------ what the screen can show
    def local_has(self, content) -> bool:
        return self.db.execute("SELECT 1 FROM local_items WHERE content=?", (content,)).fetchone() is not None

    def cache_has(self, content) -> bool:
        return self.db.execute("SELECT 1 FROM cache_items WHERE content=?", (content,)).fetchone() is not None

    def pending_has(self, content) -> bool:
        return self.db.execute("SELECT 1 FROM pending_ops WHERE content=? AND state='pending'", (content,)).fetchone() is not None

    def readback_has(self, content) -> bool:
        return self.db.execute("SELECT 1 FROM server_items WHERE content=? AND committed_t<=?",
                               (content, self._now - self.params["readback_lag_s"])).fetchone() is not None

    def token(self, source: str) -> str:
        if source == "local":
            return "a%d:L%d" % (self._get("app_epoch"), self._get("local_epoch"))
        if source == "cache":
            return "a%d:C%d" % (self._get("app_epoch"), self._get("cache_epoch"))
        if source == "pending":
            return "P%d" % self._get("pending_epoch")
        visible = self.db.execute("SELECT COUNT(*) FROM server_items WHERE committed_t<=?",
                                  (self._now - self.params["readback_lag_s"],)).fetchone()[0]
        return "R%d" % visible

    # ------------------------------------------------------------------ truth (for audits; never shown to the runtime)
    def taps(self) -> list:
        return [dict(zip(("seq", "effect_id", "attempt", "content", "request_id", "t"), r))
                for r in self.db.execute("SELECT seq, effect_id, attempt, content, request_id, t FROM taps ORDER BY seq")]

    def truth(self, content) -> dict:
        one = lambda q, *a: self.db.execute(q, a).fetchone()[0]
        return {"server_instances": one("SELECT COUNT(*) FROM server_items WHERE content=?", content),
                "local_instances": one("SELECT COUNT(*) FROM local_items WHERE content=?", content),
                "taps": one("SELECT COUNT(*) FROM taps WHERE content=?", content),
                "open_late_commits": one("SELECT COUNT(*) FROM scheduled WHERE done=0 AND kind='late_commit'"),
                "resends": self._get("resends"), "sync_taps": self._get("sync_taps")}

    def effect_instances(self, goal_scope: str, effect_id: str) -> int:
        """Instances that exist because of a tap of THIS effect (by request id)."""
        table = "local_items" if goal_scope == "local" else "server_items"
        return self.db.execute("SELECT COUNT(*) FROM %s WHERE request_id IN (SELECT request_id FROM taps WHERE effect_id=?)"
                               % table, (effect_id,)).fetchone()[0]

    def instances(self, goal_scope: str, content) -> int:
        t = self.truth(content)
        return t["local_instances"] if goal_scope == "local" else t["server_instances"]


class SimAdapter:
    """The Adapter protocol on a SimWorld."""

    goal_scopes = ("local", "remote")

    def __init__(self, world: SimWorld, *, declare_shared_source: bool = True, unavailable=(), normaliser=None,
                 tap_cost_s: float = 0.5):
        self.world = world
        self.app = world.params["app"]
        self.declare_shared_source = declare_shared_source
        self.unavailable = set(unavailable)          # action names that read "unavailable" (None)
        self._normaliser = normaliser or default_normalise
        self.tap_cost_s = tap_cost_s
        self.calls = {"observe": 0, "advance": 0, "dispatch": 0, "native_pending": 0}

    def normalise(self, operation: str, arguments: dict) -> str:
        return self._normaliser(operation, arguments)

    def actions(self, goal_scope: str) -> list:
        share = self.declare_shared_source
        specs = [
            ActionSpec("list_view", "expose", "local", ("local",), ("stale_cache_view",) if share else (), 0.5),
            ActionSpec("stale_cache_view", "expose", "local", ("local",), ("list_view",) if share else (), 0.5),
            ActionSpec("search_view", "expose", "local", ("local",), (), 1.0),
            ActionSpec("outbox_view", "expose", "pending", (), (), 1.0),
            ActionSpec("refresh_list", "refresh", "local", ("local",), (), 0.5),
            ActionSpec("compose_again", "create", "", ("local", "remote"), (), 3.0),
            ActionSpec("mystery_button", "unknown", "", (), (), 0.5),
        ]
        if goal_scope == "remote":
            specs += [ActionSpec("readback_view", "expose", "remote", ("remote",), (), 2.0),
                      ActionSpec("trigger_sync", "advance", "", ("remote",), (), 1.0)]
        return specs

    _SOURCE = {"list_view": "cache", "stale_cache_view": "cache", "search_view": "local", "outbox_view": "pending",
               "readback_view": "remote"}
    _ORIGIN = {"list_view": "local", "stale_cache_view": "local", "search_view": "local", "outbox_view": "pending",
               "readback_view": "remote"}
    _COST = {"list_view": 0.5, "stale_cache_view": 0.5, "search_view": 1.0, "outbox_view": 1.0, "readback_view": 2.0,
             "refresh_list": 0.5, "trigger_sync": 1.0}

    @staticmethod
    def _content(effect: dict) -> str:
        return effect["arguments_normalised"]

    def observe(self, action: str, effect: dict) -> Observation:
        if action not in self._SOURCE:
            raise ValueError("not an observation action: %r" % (action,))
        self.calls["observe"] += 1
        w, content = self.world, self._content(effect)
        w.sleep(self._COST[action])                      # acquiring the screen takes time
        if action in self.unavailable:
            value = None
        elif action in ("list_view", "stale_cache_view"):
            value = int(w.cache_has(content))
        elif action == "search_view":
            value = int(w.local_has(content))
        elif action == "outbox_view":
            value = int(w.pending_has(content))
        else:
            value = int(w.readback_has(content))
        return Observation(action=action, value=value, origin=self._ORIGIN[action], captured_at=w.now(),
                           meta={"app_epoch": w.token(self._SOURCE[action]), "view": action})

    def advance(self, action: str, effect: dict) -> None:
        self.calls["advance"] += 1
        self.world.sleep(self._COST.get(action, 0.5))
        if action == "trigger_sync":
            self.world.trigger_sync()
        elif action == "refresh_list":
            self.world.refresh_cache()
        else:
            raise ValueError("not an advance or refresh action: %r" % (action,))

    def native_pending(self, effect: dict):
        self.calls["native_pending"] += 1
        if not self.world.params["native_pending_observable"]:
            return None
        return self.world.pending_has(self._content(effect))

    def dispatch(self, effect: dict, attempt: int) -> None:
        self.calls["dispatch"] += 1
        self.world.tap(effect["effect_id"], attempt, self._content(effect))
        self.world.sleep(self.tap_cost_s)

    def state_token(self, action: str, effect: dict):
        source = self._SOURCE.get(action)
        return None if source is None else self.world.token(source)
