# `gx` version 2: how a device harness calls the runtime, and what it promises

Pure Python, standard library only. Put `runtime-v2/` on `sys.path`. Spec: `reframe.md` Sections 3 to 6.
Measured behaviour, findings and deviations: `RESULTS.md`. This is `runtime/` plus a second final state
(`ABANDONED`), per-effect deadlines with expiry notices, eight more crash hooks, a stricter audit, and a store
option for the power-cut control. Every call of `runtime/API.md` works unchanged; the test files of `runtime/tests`
pass here byte for byte. A store written by `runtime/` is schema 1 and is refused unless opened with
`Store(path, migrate=True)` (after which `runtime/` refuses it).

## Imports

```python
from gx import (Store, Gateway, EventBus, Policy, Wait, passive, active, run, PolicyRunner,
                Scheduler, fixed, event_driven, Backoff, certify, min_n, write_certificate,
                ActionSpec, Observation, Adapter, default_normalise,
                HOOKS, NEW_HOOKS, ALL_HOOKS, Crash, raise_at, sigkill_at, counting_hook,
                ABANDONED, FINAL_STATES, ExpiredError, migrate_v1)
from gx.audit import audit          # I1 to I5, SM and EX on a reopened store, against the taps the device saw
```

## Definitions

Reviewers called the earlier definitions underspecified. These are the ones the code and the audit use.

| Term | Definition |
|---|---|
| Effect | One row of `effects`: one thing the user wants to happen once. Identified by the runtime (`effect_id`), keyed by `(task_key, app, account, operation, slot)`. Its arguments, goal scope and deadline are fixed when it is prepared. |
| Attempt | One row of `attempts`, numbered 1, 2, ... within an effect: one authorisation to send the commit tap at most once. Created in the same transaction as its permit and as the authority record that justifies it. |
| Permit | One row of `permits`, exactly one per attempt. States: `unconsumed` -> `consumed` or `revoked`; both are final. |
| Tap | One call of `adapter.dispatch(effect, attempt)` as the outside world saw it. |
| Attempt status | Open: `PREPARED`, `MAY_HAVE_DISPATCHED`, `PENDING`, `UNRESOLVED`. Closed: `CONFIRMED`, `ABSENT` (superseded under `terminal_absence`), `OVERRIDDEN` (superseded under `user`), `ABANDONED`. |
| Open attempt | An attempt whose status is open: the runtime has not confirmed it, superseded it under an authority, or had it abandoned by the user. "Unresolved attempt" in I3 means this. |
| Effect status | `PREPARED`, `MAY_HAVE_DISPATCHED`, `PENDING`, `UNRESOLVED`, `REISSUE_AUTHORIZED`, `CONFIRMED`, `ABANDONED`. |
| Final state | `CONFIRMED` or `ABANDONED`. No transition leaves a final state (store check and a trigger). An effect that is not final is **open**. |
| Expired | A flag on an open effect (`expired_at`), not a state: its deadline passed and a sweep saw it. Set once. |
| Authority | `first` (attempt 1 of a proposal), `native_resume` (no new attempt), `terminal_absence` and `user` (a new attempt), `user` with decision `distinct` (a rule-2 split) or `abandon` (a final state). Every one except `first` is a row of `authorities` with its evidence. |

State machine (`gx.store.TRANSITIONS`; the first five lines without `ABANDONED` are `reframe.md` Section 3.2 verbatim, `gx.store.EFFECT_TRANSITIONS`):

```text
PREPARED            -> MAY_HAVE_DISPATCHED | ABANDONED
MAY_HAVE_DISPATCHED -> PENDING | CONFIRMED | UNRESOLVED | REISSUE_AUTHORIZED | ABANDONED
PENDING             -> CONFIRMED | UNRESOLVED | ABANDONED
UNRESOLVED          -> PENDING | CONFIRMED | REISSUE_AUTHORIZED | ABANDONED
REISSUE_AUTHORIZED  -> MAY_HAVE_DISPATCHED | ABANDONED          (new attempt, same effect)
CONFIRMED, ABANDONED: final
```

## Invariants for the extended state machine

Each is a statement about the store as recovered after any crash, together with the taps the world received.
"Enforced" is what stops a wrong write; "audited" is what `gx.audit.audit` checks afterwards.

- **I1, one dispatch per permit, after its commit, and none after an abandon.** For every attempt *a*: the world
  received at most one tap for *a*; if it received one, *a*'s permit is `consumed` in the recovered store, and the
  tap is not earlier than that commit; a `revoked` permit has no tap; no permit of an `ABANDONED` effect is consumed
  after the abandon. A permit is `unconsumed` exactly while its attempt is `PREPARED`.
  Enforced: `consume_permit` is one transaction (conditional update of the permit, attempt and effect to
  `MAY_HAVE_DISPATCHED`) and the gateway taps only after it returns; triggers make `consumed` and `revoked` final.
  Audited against the tap log; the two time comparisons only when `shared_clock=True`.
- **I2, no silent new attempt.** Attempt 1 has authority `first`, or `user` with a `distinct` record. Every later
  attempt has authority `terminal_absence` or `user` and exactly one authority record, written in the transaction
  that created it and before its permit was consumed. `terminal_absence`: at most one per effect, with a policy
  hash, citing at least one absent reading of the previous attempt, with no positive reading of that attempt on
  record. `user`: evidence `user_accepted` is `True`. No authority record names an attempt that does not exist.
  Enforced: `authorize_new_attempt` is one transaction; `attempts.authority` is fixed by a trigger.
- **I3, one open attempt per open effect.** An open effect has exactly one open attempt, it is the current
  attempt, and its status corresponds to the effect's (`PREPARED` for `PREPARED` and `REISSUE_AUTHORIZED`). A final
  effect has none. An attempt that has a successor is `ABSENT` or `OVERRIDDEN`, as the successor's authority says.
  Enforced: partial unique index `attempts_one_open`.
- **I4, a final state is backed by what is on record.** Arguments, goal scope, task key and deadline are those of
  the preparing proposal and never change. `CONFIRMED` cites a positive reading of this effect whose origin is the
  recorded goal scope and which bears on it. `ABANDONED` cites a `user` authority record with decision `abandon`
  and `user_accepted` `True`. *This widens the wording of `reframe.md` ("completion is checked against the goal
  recorded at preparation") to the second final state.*
  Enforced: trigger `effects_identity_immutable`; `set_status` and `abandon` check the evidence in their transaction.
- **I5, open effects are never dropped.** No effect row is ever deleted. `pending()` on a freshly opened store
  returns exactly the effects that are not final, expired ones included. Every effect the harness was handed and
  every effect that received a tap is in the store; no row of any table belongs to an effect that is not there.
  Enforced: trigger `effects_no_delete` (and the same for attempts, permits, notices).
- **SM.** The transition log of every effect starts at `PREPARED`, follows `TRANSITIONS`, and ends at its status.
- **EX, expiry.** An effect is flagged expired at most once, at or after its deadline, with exactly one `expired`
  notice. No `terminal_absence` is granted at or after the deadline. No permit under `first` or `terminal_absence`
  is consumed at or after the deadline; one under `user` only if that authority was recorded at or after the
  expiry. Every open effect whose deadline is at or before the harness's last sweep (`swept_at`) is flagged.

What these do not say: that a tap applied, that absence was concluded correctly, or that the user was right.

Clock. The store's clock is `time.time` unless a harness injects one. The audit judges the order of two events by
the transition log's sequence numbers, not by timestamps, and reports `store_clock_went_backwards`; only EX compares
a timestamp with a deadline, as the runtime did when it decided. A clock stepped backwards delays an expiry.

## Adapter (the device side)

Unchanged from `runtime/API.md`: implement the `Adapter` protocol of `gx/adapter.py`. The `effect` dict now also
carries `deadline`, `expired_at` and `expired`.

## Calls

| Step | Call | Notes |
|---|---|---|
| Construct | `store = Store(path, fullfsync=False, synchronous="FULL", migrate=False)`; `gw = Gateway(store, adapter, hook=None, default_deadline_s=None, on_notice=None, rule2_expired="hold", rule2_confirmed_window_s=None)` | WAL. `synchronous` exists for the power-cut control; anything but `FULL` gives up I1 under power loss (`RESULTS.md` Section 3). |
| Propose | `p = gw.propose(task_key, app, account, operation, arguments, goal_scope, wording=None, slot=0, deadline_s=None)` | `p.resolution` is `new`, `same_effect` (rule 1) or `suspected_same` (rule 2). Dispatch only if `p.dispatchable`. `p.expired`, `p.blocker_expired`, `p.notice_id` are new; `p.blocker_confirmed_recently` belongs to the optional rule 2c (below). |
| Dispatch | `r = gw.dispatch(p.effect_id)` | Consumes the single permit and commits, then taps. Refusals now include `refused:expired` and `refused:status_abandoned`. |
| Recover | `traj = run(policy, effect_id, gateway=gw, clock=..., sleep=..., events=bus)` | As before. Never asks for `terminal_absence` past the deadline (`traj.expired`). |
| After a kill | open a new `Store(path)` and `Gateway`; `for e in gw.pending(): ...` | `pending()` is every effect that is not final; it runs the expiry sweep first, so `e["expired"]` is current. `PREPARED` and not expired: dispatch it; otherwise `run` the policy. |
| Authorities | `gw.authorize(effect_id, "native_resume" \| "terminal_absence" \| "user", evidence)`; `gw.authorize_distinct(p, evidence)` | As before. `terminal_absence` is refused with `refused:expired` past the deadline. |
| Abandon | `gw.abandon(effect_id, {"user_accepted": True, ...})` | The `user` authority ends an open effect. One transaction: authority row (decision `abandon`, evidence, the status it was abandoned in), open attempt closed, unconsumed permit revoked, obligation closed. Refused (not raised) without acceptance or on a final effect. |
| Expiry | `gw.expire_due()`; `gw.notices()`; `gw.ack_notice(id)`; callback `on_notice(notice)` | The sweep flags open effects past their deadline and queues one `expired` notice each. It runs inside `pending`, `propose`, `dispatch`, `authorize`, every policy run and every scheduler wake-up (the scheduler wakes up for the next deadline). Delivery to `on_notice` is at least once. |
| Scheduler | `Scheduler(gw, policy, fixed(30) \| event_driven((...), Backoff(5, 2, 300)), ...).run(horizon_s)` | As before; `report.expired` lists what was flagged during the run. Expired effects are still checked. |
| Certify | `traj.to_record(...)`, `certify(records, alpha, beta, delta, contexts=[...])` | Unchanged. |
| Crash hooks | `Gateway(..., hook=fn)` with `fn(name, context)`; names in `ALL_HOOKS` | `HOOKS` are the six of `runtime/`. `NEW_HOOKS`: `after_reading_before_authority`, `after_authority_grant_before_new_attempt` (inside the authority transaction), `after_reissue_permit_before_dispatch`, `after_advance_action_before_record`, `after_advance_before_reading`, `after_wakeup_before_check`, `after_check_before_reschedule`, `after_expiry_commit_before_notify`. `raise_at`, `sigkill_at`, `counting_hook` take any of them. |
| Audit | `audit(store_path, taps, expected=None, known_effect_ids=(), store_cls=None, swept_at=None, shared_clock=False)` | `taps`: `{"effect_id", "attempt"[, "t"]}` for every commit tap the device received. Pass `known_effect_ids` (effect ids the harness wrote down outside the store), `swept_at` (store-clock time of the last `expire_due`) and, only if tap times are on the store's clock, `shared_clock=True`. Returns `{"ok", "violations": {"I1": [...], ..., "SM": [...], "EX": [...]}}`. |

## Identity and the lifecycle

1. Same `task_key` and slot as an existing effect: it **is** that effect, whatever its status. If the effect is
   final (`CONFIRMED` or `ABANDONED`), the proposal is not dispatchable; if it is expired, only when the user has
   created its current attempt after the expiry. An abandon binds the task key.
2. Otherwise, equal app, account, operation and normalised arguments to a **candidate**: suspected same, dispatch
   refused, only the `user` authority can override. A candidate is an effect that is not final and is not an expired
   effect whose permit was never consumed. So an `ABANDONED` effect never blocks another task, and neither does an
   expired effect that was never sent. An expired effect that may have dispatched still blocks
   (`rule2_expired="hold"`, the default): the refusal sets `p.blocker_expired`, queues a `blocked_by_expired`
   notice, and ends when the user abandons the expired effect or calls `authorize_distinct`. It does not end by
   itself. `rule2_expired="release"` makes no expired effect a candidate; `RESULTS.md` Section 4 measures both.
3. Otherwise: a new effect.

### Identity rule 2c: an identical proposal shortly after a confirmation (optional, off by default)

`Gateway(store, adapter, ..., rule2_confirmed_window_s=None)`. With `None` (the default) nothing below applies and
every result recorded before 26 November 2026 is unchanged. With a number W >= 0:

2c. Between rules 2 and 3. If no open candidate exists (rule 2 did not fire) and there is an effect with equal app,
    account, operation and normalised arguments that (i) is `CONFIRMED`, (ii) has a consumed permit, i.e. was
    dispatched, and (iii) whose transition to `CONFIRMED` was committed at most W seconds before this proposal, then
    the proposal is `suspected_same`: `p.rule == 2`, `p.dispatchable` is `False`, `p.effect_id` is the handle of the
    most recently confirmed such effect (`p.candidates` lists all of them, newest first),
    `p.blocker_confirmed_recently` is the age in seconds (a float; `None` in every other case) and `p.reason` starts
    with `suspected_same_effect_confirmed_recently`. No effect, attempt or permit is created; the only write is the
    proposal row (`resolution='suspected_same'`, `logical_id` = the handle). `dispatch(p.effect_id)` is refused, as
    for any confirmed effect.

| Question | Answer |
|---|---|
| Which clock | The store clock. The age is the store time of the proposal's transaction minus the `t` of the effect's `CONFIRMED` row in `transitions` (written in the transaction that confirmed it). Inside the window means age <= W; exactly W is inside. |
| Clock stepped backwards | A confirmation stamped later than the proposal counts as inside the window and is reported with age 0.0. A clock stepped backwards therefore prolongs the block; it never shortens it. |
| Controller restart | Nothing is kept in memory. The decision reads `effects`, `permits` and `transitions`, so a block that was in force before a kill is in force after the reopen, for the rest of the window. W itself is configuration: pass it again when the gateway is rebuilt (a gateway built without it does not apply the rule). |
| What never blocks | An `ABANDONED` effect; an effect whose permit was never consumed; an effect confirmed more than W seconds ago; an effect with different normalised arguments, another account, operation or app. An open identical effect blocks under rule 2 as before (then `blocker_confirmed_recently` is `None`). |
| Same task key | Rule 1 answers first: the proposal is that effect (`same_effect`), with or without the option. |
| The way out | Only the `user` authority: `gw.authorize_distinct(p, {"user_accepted": True, ...})`, the call that already separates a rule-2 pair. One transaction: a new effect under the proposal's task key, attempt 1 under authority `user` with decision `distinct`, evidence recorded with `suspected_same_as` = the handle and the proposal id; the proposal row becomes `user_distinct`. The returned proposal is dispatchable. A later proposal under that task key is rule 1. No new call was added. |
| Reading the reason later | `store.rule2c_age(proposal_id)` returns the age for a proposal that rule 2c refused and `None` otherwise (read-only; the gateway uses it to fill `blocker_confirmed_recently`). |
| With `rule2=False` | Rule 2c is off as well. |

What it costs: a second identical effect that the user really wants inside the window is refused until the user says
so; the refusal is visible to the caller, never a silent merge. What it does not do: catch a replan that arrives after
the window, or one whose arguments differ after normalisation. Numbers: `RESULTS.md` Section 6. Tests:
`tests/test_rule2_confirmed_window.py`; crash points: `e0_rule2c.py`.

```python
gw = Gateway(Store(path), adapter, rule2_confirmed_window_s=600)
p = gw.propose("task-1", "element", "alice", "send_message", {"text": "see you at six", "room": "ops"}, "remote")
gw.dispatch(p.effect_id); run(policy, p.effect_id, gateway=gw)               # ... CONFIRMED
q = gw.propose("task-1-restarted", "element", "alice", "send_message", {"text": "See you at six", "room": "ops"}, "remote")
assert q.resolution == "suspected_same" and not q.dispatchable and q.effect_id == p.effect_id
assert q.blocker_confirmed_recently is not None                              # seconds since the confirmation
d = gw.authorize_distinct(q, {"user_accepted": True, "note": "yes, twice"})  # only the user separates the two
assert d.dispatchable and d.effect_id != p.effect_id
```

## Example (runs against the simulated app, a test double)

```python
import os, tempfile
from gx import (Store, Gateway, EventBus, Wait, active, run, Scheduler, event_driven, Backoff, certify, raise_at, Crash)
from gx.simapp import SimWorld, SimAdapter

path = os.path.join(tempfile.mkdtemp(), "effects.db")
bus = EventBus()
world = SimWorld(None, "applied_reply_lost", events=bus)        # server committed, reply lost
adapter = SimAdapter(world)
gw = Gateway(Store(path, clock=world.now), adapter, hook=raise_at("after_tap_before_observation"))
policy = active(adapter, "remote", waits=(Wait("event", 10, "sync_finished"), Wait("fixed", 5)), horizon_s=120)

p = gw.propose("task-1", "simapp", "acct", "create_event", {"title": "Lunch with Bob"}, "remote", deadline_s=600)
try:
    gw.dispatch(p.effect_id)                                     # permit commit, then the tap
except Crash:                                                    # the controller dies right after the tap
    gw.store.close()

gw = Gateway(Store(path, clock=world.now), SimAdapter(world), on_notice=print)   # restart: reopen from disk
again = gw.propose("task-1", "simapp", "acct", "create_event", {"title": "lunch w/ Bob"}, "remote")
assert again.effect_id == p.effect_id and not again.dispatchable # rule 1: the same effect, no new permit
assert not gw.dispatch(p.effect_id).dispatched                   # a consumed permit cannot dispatch
records = []
for effect in gw.pending():                                      # everything that is not CONFIRMED or ABANDONED
    traj = run(policy, effect["effect_id"], gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
    n = world.instances("remote", effect["arguments_normalised"])    # on a rig: server truth at the horizon
    records.append(traj.to_record("reply_lost", dup=int(n > 1), false_completion=int(traj.status == "CONFIRMED" and n == 0)))
sched = Scheduler(gw, policy, event_driven(("sync_finished", "connectivity_restored"), Backoff(5, 2, 60)),
                  clock=world.now, sleep=world.sleep, events=bus)
bus.raise_event("connectivity_restored", app="simapp")           # the harness raises named signals
report = sched.run(60)                                           # serves what is still open; flags what expires
cert = certify(records, alpha=0.10, beta=0.10, delta=0.05, contexts=["reply_lost"])
print(traj.status, traj.authority, len(world.taps()), report.wakeups, cert["pass"], round(cert["cells"][0]["upper_bound"], 3))
```

Prints `CONFIRMED native_resume 1 0 False 0.975`: resolved by the app's own resend before the deadline, one tap in
total, nothing left for the scheduler, and one trajectory is far from a certificate. Had the effect still been open
600 s after the proposal, `on_notice` would have been called once with an `expired` notice, the effect would have
stayed in `pending()`, and the user's choices would have been `gw.abandon(...)` or `gw.authorize(..., "user", ...)`.
On a device, drop `clock`/`sleep` (defaults are `time.monotonic` and `time.sleep`) and pass your adapter.
