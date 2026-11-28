"""gx.audit: check invariants I1 to I5 on a store that was reopened from disk.

The audit is deliberately independent of the gateway: it reads the tables with
plain SQL and compares them with the taps that the outside world actually saw
(the simulated world in tests, the device's own tap log on a rig).  The only
runtime call is `Store(path).pending()`, which is the thing I5 is about.

    audit(store_path, taps, expected=None) -> {"ok": bool, "violations": {"I1": [...], ...}, ...}

taps      iterable of {"effect_id", "attempt"} (or pairs): every commit tap the world received
expected  optional {task_key: {"goal_scope": ..., "arguments": normalised string}}: what the
          harness knows it proposed first, to check I4 against something the store did not write
"""
from __future__ import annotations

import json
import sqlite3

from .store import ATTEMPT_OPEN, CONFIRMED, EFFECT_TRANSITIONS, PREPARED, REISSUE_AUTHORIZED, Store

INVARIANTS = ("I1", "I2", "I3", "I4", "I5")
CHECKS = INVARIANTS + ("SM",)      # SM: the transition log follows the state machine of Section 3.2


def audit(store_path, taps, expected=None, known_effect_ids=()) -> dict:
    v = {name: [] for name in CHECKS}

    # I5 uses the runtime's own pending() on a freshly opened store: "after a restart".
    pending_ids = None
    try:
        store = Store(store_path)
        try:
            pending_ids = [e["effect_id"] for e in store.pending()]
        finally:
            store.close()
    except Exception as exc:          # a store the runtime refuses to open cannot return its pending effects
        v["I5"].append("the store could not be reopened: %s: %s" % (type(exc).__name__, exc))

    db = sqlite3.connect(store_path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        effects = {r["logical_id"]: dict(r) for r in db.execute("SELECT * FROM effects")}
        attempts = [dict(r) for r in db.execute("SELECT * FROM attempts ORDER BY logical_id, attempt_no")]
        permits = {(r["logical_id"], r["attempt_no"]): dict(r) for r in db.execute("SELECT * FROM permits")}
        permit_rows = db.execute("SELECT COUNT(*) FROM permits").fetchone()[0]
        authorities = [dict(r) for r in db.execute("SELECT * FROM authorities ORDER BY authority_id")]
        observations = {r["obs_id"]: dict(r) for r in db.execute("SELECT * FROM observations")}
        transitions = [dict(r) for r in db.execute("SELECT * FROM transitions ORDER BY seq")]
        proposals = [dict(r) for r in db.execute("SELECT * FROM proposals ORDER BY proposal_id")]
    finally:
        db.close()

    tap_count = {}
    for tap in taps:
        key = (tap["effect_id"], int(tap["attempt"])) if isinstance(tap, dict) else (tap[0], int(tap[1]))
        tap_count[key] = tap_count.get(key, 0) + 1

    # ---- I1: one dispatch per permit; the tap only after the permit commit
    if permit_rows != len(permits):
        v["I1"].append("more than one permit for some attempt")
    for key, n in sorted(tap_count.items()):
        if n > 1:
            v["I1"].append("%d taps on the permit of %s attempt %d" % (n, *key))
        permit = permits.get(key)
        if permit is None:
            v["I1"].append("tap on %s attempt %d, which has no permit" % key)
        elif permit["state"] != "consumed":
            v["I1"].append("tap on %s attempt %d before its permit was consumed" % key)
    by_effect = {}
    for a in attempts:
        by_effect.setdefault(a["logical_id"], []).append(a)
        permit = permits.get((a["logical_id"], a["attempt_no"]))
        if permit is None or permit["permit_id"] != a["permit_id"]:
            v["I1"].append("attempt %s#%d has no matching permit" % (a["logical_id"], a["attempt_no"]))
            continue
        consumed = permit["state"] == "consumed"
        if consumed != (a["status"] != PREPARED) or consumed != (a["t_permit_consumed"] is not None):
            v["I1"].append("permit %s is %s but attempt %s#%d is %s" % (permit["permit_id"], permit["state"],
                                                                         a["logical_id"], a["attempt_no"], a["status"]))
    for effect_id in {k[0] for k in tap_count}:
        consumed = sum(1 for (eid, _), p in permits.items() if eid == effect_id and p["state"] == "consumed")
        total = sum(n for (eid, _), n in tap_count.items() if eid == effect_id)
        if total > consumed:
            v["I1"].append("%s: %d taps for %d consumed permits" % (effect_id, total, consumed))

    # ---- I2: no attempt without a recorded authority
    for effect_id, rows in by_effect.items():
        if [a["attempt_no"] for a in rows] != list(range(1, len(rows) + 1)):
            v["I2"].append("%s: attempt numbers are not 1..n" % effect_id)
        if sum(1 for a in rows if a["authority"] == "terminal_absence") > 1:
            v["I2"].append("%s: more than one controller reissue" % effect_id)
        for a in rows:
            no, authority = a["attempt_no"], a["authority"]
            if authority == "first":
                if no != 1:
                    v["I2"].append("%s#%d claims authority `first`" % (effect_id, no))
                continue
            if authority not in ("terminal_absence", "user"):
                v["I2"].append("%s#%d has authority %r" % (effect_id, no, authority))
                continue
            record = [r for r in authorities if r["logical_id"] == effect_id and r["authority"] == authority
                      and r["new_attempt_no"] == no]
            if len(record) != 1:
                v["I2"].append("%s#%d: %d authority records for %s" % (effect_id, no, len(record), authority))
                continue
            evidence = json.loads(record[0]["evidence"] or "{}")
            if not evidence:
                v["I2"].append("%s#%d: authority %s has no evidence" % (effect_id, no, authority))
            if a["t_permit_consumed"] is not None and record[0]["t"] > a["t_permit_consumed"]:
                v["I2"].append("%s#%d: permit consumed before the authority was recorded" % (effect_id, no))
            if authority == "terminal_absence":
                ids = evidence.get("observation_ids") or []
                if not record[0]["policy_hash"] or not ids:
                    v["I2"].append("%s#%d: terminal_absence without policy hash or absent readings" % (effect_id, no))
                for obs_id in ids:
                    obs = observations.get(obs_id)
                    if obs is None or obs["logical_id"] != effect_id or obs["attempt_no"] != no - 1 or obs["value"] != 0:
                        v["I2"].append("%s#%d: terminal_absence cites reading %r, which is not an absent reading of "
                                       "the previous attempt" % (effect_id, no, obs_id))
            if authority == "user" and evidence.get("user_accepted") is not True:
                v["I2"].append("%s#%d: user authority without acceptance" % (effect_id, no))
    for effect_id in effects:
        if effect_id not in by_effect:
            v["I2"].append("%s has no attempt" % effect_id)
    for r in authorities:
        if r["authority"] == "native_resume" and r["new_attempt_no"] is not None:
            v["I2"].append("%s: native_resume created attempt %s" % (r["logical_id"], r["new_attempt_no"]))

    # ---- I3: at most one unresolved attempt per effect, and it is the current one
    for effect_id, eff in effects.items():
        rows = by_effect.get(effect_id, [])
        open_rows = [a for a in rows if a["status"] in ATTEMPT_OPEN]
        if len(open_rows) > 1:
            v["I3"].append("%s has %d open attempts" % (effect_id, len(open_rows)))
        if eff["status"] == CONFIRMED:
            if open_rows:
                v["I3"].append("%s is CONFIRMED with an open attempt" % effect_id)
        elif len(open_rows) == 1:
            a = open_rows[0]
            want = PREPARED if eff["status"] in (PREPARED, REISSUE_AUTHORIZED) else eff["status"]
            if a["attempt_no"] != eff["current_attempt"] or a["status"] != want:
                v["I3"].append("%s is %s but its open attempt #%d is %s" % (effect_id, eff["status"], a["attempt_no"],
                                                                            a["status"]))
        else:
            v["I3"].append("%s is %s with no open attempt" % (effect_id, eff["status"]))

    # ---- I4: completion judged against the goal recorded at preparation
    first = {}
    for p in proposals:
        if p["resolution"] in ("new", "user_distinct"):
            first.setdefault(p["logical_id"], p)
    for effect_id, eff in effects.items():
        p = first.get(effect_id)
        if p is None:
            v["I4"].append("%s has no preparing proposal on record" % effect_id)
        elif (p["goal_scope"], p["arguments"], p["task_key"]) != (eff["goal_scope"], eff["arguments"], eff["task_key"]):
            v["I4"].append("%s: goal or arguments differ from the preparing proposal" % effect_id)
        want = (expected or {}).get(eff["task_key"])
        if want and (want["goal_scope"], want["arguments"]) != (eff["goal_scope"], eff["arguments"]):
            v["I4"].append("%s: goal or arguments differ from what the harness first proposed" % effect_id)
        if eff["status"] == CONFIRMED:
            confirming = [t for t in transitions if t["logical_id"] == effect_id and t["to_status"] == CONFIRMED]
            obs = observations.get(confirming[-1]["evidence_obs_id"]) if confirming else None
            if (obs is None or obs["logical_id"] != effect_id or obs["value"] != 1 or obs["origin"] != eff["goal_scope"]
                    or eff["goal_scope"] not in json.loads(obs["bears_on"])):
                v["I4"].append("%s is CONFIRMED without a positive reading for its recorded goal %r"
                               % (effect_id, eff["goal_scope"]))
    for task_key in (expected or {}):
        if not any(e["task_key"] == task_key for e in effects.values()) and any(
                p["task_key"] == task_key for p in proposals):
            v["I4"].append("task %r was proposed but has no effect" % task_key)

    # ---- I5: unresolved effects are never dropped
    raw_pending = sorted(eid for eid, e in effects.items() if e["status"] != CONFIRMED)
    if pending_ids is not None and sorted(pending_ids) != raw_pending:
        v["I5"].append("pending() returned %d effects, the table holds %d unresolved" % (len(pending_ids), len(raw_pending)))
    for effect_id in sorted({k[0] for k in tap_count} | set(known_effect_ids)):
        if effect_id not in effects:
            v["I5"].append("effect %s was dispatched or handed out but is not in the store" % effect_id)
    seen_status = {}
    for t in transitions:
        prev = seen_status.get(t["logical_id"])
        if t["from_status"] != prev or (prev is not None and t["to_status"] not in EFFECT_TRANSITIONS[prev]):
            v["SM"].append("%s: logged transition %s -> %s after %s is not in the state machine"
                           % (t["logical_id"], t["from_status"], t["to_status"], prev))
        seen_status[t["logical_id"]] = t["to_status"]
    for effect_id, eff in effects.items():
        if seen_status.get(effect_id) != eff["status"]:
            v["SM"].append("%s: status %s does not match its transition log (%s)" % (effect_id, eff["status"],
                                                                                    seen_status.get(effect_id)))

    return {"ok": not any(v.values()), "violations": v,
            "n_effects": len(effects), "n_attempts": len(attempts), "n_taps": sum(tap_count.values()),
            "max_taps_per_permit": max(tap_count.values(), default=0),
            "statuses": {eid: e["status"] for eid, e in effects.items()},
            "pending": pending_ids if pending_ids is not None else raw_pending}
