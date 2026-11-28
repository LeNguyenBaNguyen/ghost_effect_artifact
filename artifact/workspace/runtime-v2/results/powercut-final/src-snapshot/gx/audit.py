"""gx.audit: check invariants I1 to I5 (and expiry) on a store that was reopened from disk.

The audit is deliberately independent of the gateway: it reads the tables with
plain SQL and compares them with the taps that the outside world actually saw
(the simulated world in tests, the device's own tap log on a rig, the host
journal in the power-cut test).  The only runtime call is `pending()` on a
freshly opened store, which is the thing I5 is about.

    audit(store_path, taps, expected=None, known_effect_ids=(), *, store_cls=None, swept_at=None,
          shared_clock=False) -> {"ok": bool, "violations": {"I1": [...], ...}, ...}

taps              iterable of {"effect_id", "attempt"[, "t"]} (or pairs): every commit tap the world received
expected          optional {task_key: {"goal_scope": ..., "arguments": normalised string}}: what the
                  harness knows it proposed first, to check I4 against something the store did not write
known_effect_ids  effect ids the harness was handed (kept outside the store): each must still be there
store_cls         the Store class whose pending() is under test (default gx.store.Store)
swept_at          store-clock time of the last expiry sweep the harness ran: every open effect whose
                  deadline is at or before it must be flagged
shared_clock      True when tap times and store times come from one clock: then a tap must not be
                  earlier than its permit commit and not later than an abandon
predecessor_check False switches off the one check that was added because a mutant got past the audit
                  (mutants_eval.py uses it to report the figure before and after)

The invariants are stated in API.md ("Invariants for the extended state machine").  Check names:
I1 to I5 as there, SM (the transition log follows the state machine), EX (expiry).
Version 2 additions over runtime/gx/audit.py are marked "v2".

Order between two events in the store is judged by the store's own sequence numbers (the
transition log), never by comparing two timestamps: the store's clock is the wall clock unless a
harness injects another, and a wall clock can be stepped backwards (the power-cut campaign met
this: RESULTS.md Section 3).  The report says how often the logged time went backwards
(`store_clock_went_backwards`).  The expiry checks compare a timestamp with a deadline, exactly as
the runtime did when it took the decision.
"""
from __future__ import annotations

import json
import sqlite3

from .store import (ABANDONED, ATTEMPT_OPEN, CONFIRMED, FINAL_STATES, MAY_HAVE_DISPATCHED, PREPARED, REISSUE_AUTHORIZED,
                    TRANSITIONS, Store)

INVARIANTS = ("I1", "I2", "I3", "I4", "I5")
CHECKS = INVARIANTS + ("SM", "EX")      # SM: the transition log follows the state machine; EX: expiry (v2)
_CHILD_TABLES = ("attempts", "permits", "observations", "obligations", "authorities", "transitions", "proposals", "notices")


def audit(store_path, taps, expected=None, known_effect_ids=(), *, store_cls=None, swept_at=None,
          shared_clock: bool = False, predecessor_check: bool = True) -> dict:
    v = {name: [] for name in CHECKS}

    # I5 uses the runtime's own pending() on a freshly opened store: "after a restart".
    pending_ids = None
    try:
        store = (store_cls or Store)(store_path)
        try:
            pending_ids = [e["effect_id"] for e in store.pending()]
        finally:
            store.close()
    except Exception as exc:          # a store the runtime refuses to open cannot return its pending effects
        v["I5"].append("the store could not be reopened: %s: %s" % (type(exc).__name__, exc))

    db = sqlite3.connect(store_path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        integrity = [r[0] for r in db.execute("PRAGMA integrity_check")]
        effects = {r["logical_id"]: dict(r) for r in db.execute("SELECT * FROM effects")}
        attempts = [dict(r) for r in db.execute("SELECT * FROM attempts ORDER BY logical_id, attempt_no")]
        permits = {(r["logical_id"], r["attempt_no"]): dict(r) for r in db.execute("SELECT * FROM permits")}
        permit_rows = db.execute("SELECT COUNT(*) FROM permits").fetchone()[0]
        authorities = [dict(r) for r in db.execute("SELECT * FROM authorities ORDER BY authority_id")]
        observations = {r["obs_id"]: dict(r) for r in db.execute("SELECT * FROM observations")}
        transitions = [dict(r) for r in db.execute("SELECT * FROM transitions ORDER BY seq")]
        proposals = [dict(r) for r in db.execute("SELECT * FROM proposals ORDER BY proposal_id")]
        notices = [dict(r) for r in db.execute("SELECT * FROM notices ORDER BY notice_id")]
        orphans = {t: db.execute("SELECT COUNT(*) FROM %s WHERE logical_id NOT IN (SELECT logical_id FROM effects)" % t
                                 ).fetchone()[0] for t in _CHILD_TABLES}
    finally:
        db.close()

    tap_count, tap_times = {}, {}
    for tap in taps:
        key = (tap["effect_id"], int(tap["attempt"])) if isinstance(tap, dict) else (tap[0], int(tap[1]))
        tap_count[key] = tap_count.get(key, 0) + 1
        if isinstance(tap, dict) and tap.get("t") is not None:
            tap_times.setdefault(key, []).append(float(tap["t"]))
    by_effect, by_authority_id = {}, {r["authority_id"]: r for r in authorities}
    for a in attempts:
        by_effect.setdefault(a["logical_id"], []).append(a)
    abandoned_at, consumed_seq, authorised_seq, clock_back, last_t = {}, {}, {}, 0, None
    for t in transitions:
        if t["to_status"] == ABANDONED:
            abandoned_at[t["logical_id"]] = t
        elif t["to_status"] == MAY_HAVE_DISPATCHED:
            consumed_seq[(t["logical_id"], t["attempt_no"])] = t["seq"]
        elif t["to_status"] == REISSUE_AUTHORIZED:
            authorised_seq[(t["logical_id"], t["attempt_no"])] = t["seq"]
        clock_back += int(last_t is not None and t["t"] < last_t)
        last_t = t["t"]

    # ---- I1: one dispatch per permit; the tap only after the permit commit; nothing after an abandon
    if permit_rows != len(permits):
        v["I1"].append("more than one permit for some attempt")
    for key, n in sorted(tap_count.items()):
        if n > 1:
            v["I1"].append("%d taps on the permit of %s attempt %d" % (n, *key))
        permit = permits.get(key)
        if permit is None:
            v["I1"].append("tap on %s attempt %d, which has no permit" % key)
        elif permit["state"] == "revoked":                                                    # v2
            v["I1"].append("tap on %s attempt %d, whose permit was revoked" % key)
        elif permit["state"] != "consumed":
            v["I1"].append("tap on %s attempt %d before its permit was consumed" % key)
        elif shared_clock and any(t < permit["consumed_at"] for t in tap_times.get(key, ())):  # v2
            v["I1"].append("tap on %s attempt %d at %.3f, before its permit commit at %.3f"
                           % (key[0], key[1], min(tap_times[key]), permit["consumed_at"]))
        gone = abandoned_at.get(key[0])
        if shared_clock and gone is not None and any(t > gone["t"] for t in tap_times.get(key, ())):   # v2
            v["I1"].append("tap on %s attempt %d after the effect was abandoned" % key)
    for a in attempts:
        permit = permits.get((a["logical_id"], a["attempt_no"]))
        if permit is None or permit["permit_id"] != a["permit_id"]:
            v["I1"].append("attempt %s#%d has no matching permit" % (a["logical_id"], a["attempt_no"]))
            continue
        state, where = permit["state"], "%s#%d" % (a["logical_id"], a["attempt_no"])
        consistent = {"unconsumed": a["status"] == PREPARED and a["t_permit_consumed"] is None,
                      "consumed": a["status"] != PREPARED and a["t_permit_consumed"] is not None,
                      "revoked": a["status"] == ABANDONED and a["t_permit_consumed"] is None}.get(state, False)
        if not consistent:
            v["I1"].append("permit %s is %s but attempt %s is %s" % (permit["permit_id"], state, where, a["status"]))
        gone = abandoned_at.get(a["logical_id"])
        if gone is not None and consumed_seq.get((a["logical_id"], a["attempt_no"]), 0) > gone["seq"]:   # v2, by log order
            v["I1"].append("permit of %s consumed after the effect was abandoned" % where)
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
            evidence = _json(record[0]["evidence"])
            if not evidence:
                v["I2"].append("%s#%d: authority %s has no evidence" % (effect_id, no, authority))
            # By log order, not by time (runtime/ compared the two timestamps).
            if (effect_id, no) in consumed_seq and consumed_seq[(effect_id, no)] < authorised_seq.get((effect_id, no), 0):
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
                # v2.  A reading is recorded under the attempt that is current, so every reading of attempt
                # no - 1 was recorded before this authority created attempt no.
                if any(o["logical_id"] == effect_id and o["attempt_no"] == no - 1 and o["effect_class"] == "expose"
                       and o["value"] == 1 for o in observations.values()):
                    v["I2"].append("%s#%d: terminal_absence granted with a positive reading of the previous attempt "
                                   "on record" % (effect_id, no))
            if authority == "user" and evidence.get("user_accepted") is not True:
                v["I2"].append("%s#%d: user authority without acceptance" % (effect_id, no))
    for effect_id in effects:
        if effect_id not in by_effect:
            v["I2"].append("%s has no attempt" % effect_id)
    for r in authorities:
        if r["authority"] == "native_resume" and r["new_attempt_no"] is not None:
            v["I2"].append("%s: native_resume created attempt %s" % (r["logical_id"], r["new_attempt_no"]))
        if r["authority"] in ("terminal_absence", "user") and r["new_attempt_no"] is not None and not any(   # v2
                a["attempt_no"] == r["new_attempt_no"] and a["authority"] == r["authority"]
                for a in by_effect.get(r["logical_id"], ())):
            v["I2"].append("%s: authority %s is on record for attempt %s, which does not exist"
                           % (r["logical_id"], r["authority"], r["new_attempt_no"]))
        if r["authority"] == "terminal_absence" and r["new_attempt_no"] is None:                             # v2
            v["I2"].append("%s: terminal_absence on record without the attempt it authorises" % r["logical_id"])

    # ---- I3: exactly one open attempt per open effect, and it is the current one; none for a final effect
    for effect_id, eff in effects.items():
        rows = by_effect.get(effect_id, [])
        open_rows = [a for a in rows if a["status"] in ATTEMPT_OPEN]
        if len(open_rows) > 1:
            v["I3"].append("%s has %d open attempts" % (effect_id, len(open_rows)))
        if eff["status"] in FINAL_STATES:
            if open_rows:
                v["I3"].append("%s is %s with an open attempt" % (effect_id, eff["status"]))
        elif len(open_rows) == 1:
            a = open_rows[0]
            want = PREPARED if eff["status"] in (PREPARED, REISSUE_AUTHORIZED) else eff["status"]
            if a["attempt_no"] != eff["current_attempt"] or a["status"] != want:
                v["I3"].append("%s is %s but its open attempt #%d is %s" % (effect_id, eff["status"], a["attempt_no"],
                                                                            a["status"]))
        elif not open_rows:
            v["I3"].append("%s is %s with no open attempt" % (effect_id, eff["status"]))
        # v2, added after mutant I3_second_open_attempt: an attempt that has a successor was closed when the
        # successor was authorised, as ABSENT (terminal_absence) or OVERRIDDEN (user), and nothing closes it later.
        for a, nxt in zip(rows, rows[1:]) if predecessor_check else ():
            want = {"terminal_absence": "ABSENT", "user": "OVERRIDDEN"}.get(nxt["authority"])
            if a["status"] != want:
                v["I3"].append("%s#%d has a successor under %s but is %s, not %s"
                               % (effect_id, a["attempt_no"], nxt["authority"], a["status"], want))

    # ---- I4: a final state is backed by what was recorded: the goal fixed at preparation, or the user
    first = {}
    for p in proposals:
        if p["resolution"] in ("new", "user_distinct"):
            first.setdefault(p["logical_id"], p)
    for effect_id, eff in effects.items():
        p = first.get(effect_id)
        if p is None:
            v["I4"].append("%s has no preparing proposal on record" % effect_id)
        elif (p["goal_scope"], p["arguments"], p["task_key"], p["deadline"]) != (
                eff["goal_scope"], eff["arguments"], eff["task_key"], eff["deadline"]):
            v["I4"].append("%s: goal, arguments or deadline differ from the preparing proposal" % effect_id)
        want = (expected or {}).get(eff["task_key"])
        if want and (want["goal_scope"], want["arguments"]) != (eff["goal_scope"], eff["arguments"]):
            v["I4"].append("%s: goal or arguments differ from what the harness first proposed" % effect_id)
        if eff["status"] == CONFIRMED:
            confirming = [t for t in transitions if t["logical_id"] == effect_id and t["to_status"] == CONFIRMED]
            obs = observations.get(confirming[-1]["evidence_obs_id"]) if confirming else None
            if (obs is None or obs["logical_id"] != effect_id or obs["value"] != 1 or obs["origin"] != eff["goal_scope"]
                    or eff["goal_scope"] not in _json(obs["bears_on"], [])):
                v["I4"].append("%s is CONFIRMED without a positive reading for its recorded goal %r"
                               % (effect_id, eff["goal_scope"]))
        if eff["status"] == ABANDONED:                                                                       # v2
            t = abandoned_at.get(effect_id)
            record = by_authority_id.get(t["authority_id"]) if t else None
            if (record is None or record["logical_id"] != effect_id or record["authority"] != "user"
                    or record["decision"] != "abandon" or _json(record["evidence"]).get("user_accepted") is not True):
                v["I4"].append("%s is ABANDONED without a recorded user authority" % effect_id)
    for task_key in (expected or {}):
        if not any(e["task_key"] == task_key for e in effects.values()) and any(
                p["task_key"] == task_key for p in proposals):
            v["I4"].append("task %r was proposed but has no effect" % task_key)

    # ---- I5: effects are never dropped; pending() returns exactly the effects that are not final
    raw_pending = sorted(eid for eid, e in effects.items() if e["status"] not in FINAL_STATES)
    if pending_ids is not None and sorted(pending_ids) != raw_pending:
        v["I5"].append("pending() returned %d effects, the table holds %d that are not final"
                       % (len(pending_ids), len(raw_pending)))
    for effect_id in sorted({k[0] for k in tap_count} | set(known_effect_ids)):
        if effect_id not in effects:
            v["I5"].append("effect %s was dispatched or handed out but is not in the store" % effect_id)
    for table, n in orphans.items():                                                                         # v2
        if n:
            v["I5"].append("%d rows of %s belong to an effect that is not in the store" % (n, table))
    if integrity != ["ok"]:                                                                                  # v2
        v["I5"].append("integrity_check: %s" % "; ".join(integrity[:3]))

    # ---- SM: the transition log follows the (extended) state machine
    seen_status = {}
    for t in transitions:
        prev = seen_status.get(t["logical_id"])
        if t["from_status"] != prev or (prev is not None and t["to_status"] not in TRANSITIONS.get(prev, ())):
            v["SM"].append("%s: logged transition %s -> %s after %s is not in the state machine"
                           % (t["logical_id"], t["from_status"], t["to_status"], prev))
        seen_status[t["logical_id"]] = t["to_status"]
    for effect_id, eff in effects.items():
        if seen_status.get(effect_id) != eff["status"]:
            v["SM"].append("%s: status %s does not match its transition log (%s)" % (effect_id, eff["status"],
                                                                                    seen_status.get(effect_id)))

    # ---- EX (v2): expiry is a flag with one notice; past the deadline the runtime dispatches and reissues nothing
    expiry_notices = {}
    for n in notices:
        if n["kind"] == "expired":
            expiry_notices.setdefault(n["logical_id"], []).append(n)
    for effect_id, eff in effects.items():
        deadline, expired_at = eff["deadline"], eff["expired_at"]
        mine = expiry_notices.get(effect_id, [])
        if expired_at is not None:
            if deadline is None or expired_at < deadline:
                v["EX"].append("%s is flagged expired before its deadline (or has none)" % effect_id)
            if len(mine) != 1:
                v["EX"].append("%s is expired with %d expiry notices in the queue" % (effect_id, len(mine)))
        elif mine:
            v["EX"].append("%s has an expiry notice but is not flagged" % effect_id)
        if deadline is None:
            continue
        if swept_at is not None and expired_at is None and eff["status"] not in FINAL_STATES and deadline <= swept_at:
            v["EX"].append("%s is open past its deadline and was not flagged by the sweep" % effect_id)
        for r in authorities:
            if r["logical_id"] == effect_id and r["authority"] == "terminal_absence" and r["t"] >= deadline:
                v["EX"].append("%s: terminal_absence granted at or after the deadline" % effect_id)
        for a in by_effect.get(effect_id, ()):
            consumed = a["t_permit_consumed"]
            if consumed is None or consumed < deadline:
                continue
            if a["authority"] != "user":
                v["EX"].append("%s#%d: permit under %s consumed at or after the deadline"
                               % (effect_id, a["attempt_no"], a["authority"]))
            elif expired_at is None or not any(
                    r["logical_id"] == effect_id and r["authority"] == "user" and r["new_attempt_no"] == a["attempt_no"]
                    and r["t"] >= expired_at for r in authorities):
                v["EX"].append("%s#%d: dispatched past the deadline on a user authority given before the expiry"
                               % (effect_id, a["attempt_no"]))
    for n in notices:
        eff = effects.get(n["logical_id"])
        if n["kind"] == "blocked_by_expired" and eff is not None and (eff["expired_at"] is None or n["t"] < eff["expired_at"]):
            v["EX"].append("%s: a blocked_by_expired notice refers to an effect that was not expired" % n["logical_id"])

    return {"ok": not any(v.values()), "violations": v,
            "n_effects": len(effects), "n_attempts": len(attempts), "n_taps": sum(tap_count.values()),
            "max_taps_per_permit": max(tap_count.values(), default=0),
            "statuses": {eid: e["status"] for eid, e in effects.items()},
            "pending": pending_ids if pending_ids is not None else raw_pending,
            "expired": sorted(eid for eid, e in effects.items() if e["expired_at"] is not None),
            "abandoned": sorted(eid for eid, e in effects.items() if e["status"] == ABANDONED),
            "n_notices": len(notices), "store_clock_went_backwards": clock_back}


def _json(text, default=None):
    try:
        return json.loads(text) if text else ({} if default is None else default)
    except ValueError:
        return {} if default is None else default
