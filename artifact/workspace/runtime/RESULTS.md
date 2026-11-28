# GhostEffect reframe: runtime (`gx`) and E0 results

Everything below is measured on the simulated app in `gx/simapp.py`, which is a **test double**, on the host
file system of one machine (macOS-26.5.2-arm64-arm-64bit-Mach-O, Python 3.15.2, SQLite 3.54.1). No device, emulator or network was used.
This file is written by `make_results.py` from `results/*.json`; do not edit it by hand.

## How to run

```sh
cd experiments/reframe-20261125-claude/runtime
python3 -m unittest discover -s tests -v     # unit tests, a few seconds
python3 e0_crash_points.py                   # E0 -> results/e0.json, results/e0_trials.jsonl (1 to 3 minutes)
python3 identity_eval.py                     # identity errors -> results/identity.json
python3 overhead.py                          # dispatch-path overhead -> results/overhead.json (1 to 2 minutes)
python3 make_results.py --run-tests          # reruns the tests, writes results/tests.json and this file
python3 make_results.py --check              # fails if this file does not match the JSON
```

Unit tests at the time of writing: **118 run, all passing** (`python3 -m unittest discover -s tests -v`, 2.4 s by unittest's own clock).

## E0: crash-point enumeration (H1)

One trial: a controller proposes one effect, dispatches it and runs the frozen policy (`e0-active-<goal>`, rule `default`, waits: event sync_finished up to 10 s; fixed 5 s;
then the scheduler, event_driven(sync_finished, connectivity_restored, app_relaunched), backoff 5 s x2 up to 60 s, serves what is still open up to the 120 s horizon). It is killed at one firing of one crash
hook. The store is reopened from disk by a fresh gateway, the agent optionally replans (`none`, `same_key_reworded`, `new_key_reformatted`) and taps "send"
again whatever the gateway answered, and recovery runs to the horizon. After every restart `gx/audit.py` reads the
tables with plain SQL and compares them with the taps the simulated world received.

- Hooks (6): `before_permit_commit`, `after_permit_commit_before_tap`, `after_tap_before_observation`, `between_observations`, `before_status_commit`, `after_status_commit`.
- Worlds (5): the three required ones (`applied_reply_lost`, `not_applied`, `applies_late`) and two more (`pending_not_sent`, `applies_late_beyond_wait`). In `applies_late` the original commits 6 s after
  the tap, inside the policy's waits; in `applies_late_beyond_wait` it commits after 60 s, outside them.
- Goal scopes: `local`, `remote`. A hook that fires several times in a run is killed at **every** firing, not only the first.
- Checks: I1 at most one tap per permit and no tap before its permit commit; I2 every attempt has a recorded
  authority with evidence, at most one controller reissue; I3 at most one open attempt; I4 goal and arguments
  unchanged since preparation and every CONFIRMED backed by a positive reading for the recorded goal; I5
  `pending()` after the restart returns every effect that is not CONFIRMED and no dispatched effect is missing;
  SM the transition log follows the state machine of Section 3.2.

### Result

| Part | Kill | Trials | Kills that landed | Trials with a violation | Max taps on one permit |
|---|---|---:|---:|---:|---:|
| One interruption, every firing x every replan | exception at the hook, store reopened | 585 | 585 | 0 | 1 |
| Second interruption during recovery, every pair of firings | exception, twice | 3059 | 3059 | 0 | 1 |
| One interruption, randomised | SIGKILL of a child process at the hook | 240 | 240 | 0 | 1 |
| Two interruptions, randomised | SIGKILL of the main child and of the recovery child | 60 | 60 | 0 | 1 |
| Random-time kill, 150 effects per child | SIGKILL after a random delay, not at a hook | 60 | 60 | 0 | 1 |
| **All kill trials** | | **4004** | | **0** | **1** |

Controls without a kill: 30 trials, 0 with a violation.

### Invariant table: trials / violations per hook and world

`viol` is the number of I1 to I5 and SM violation messages summed over the trials of the cell. "Second" counts
trials by the hook of the second kill (during recovery); the first kill of those trials ranges over all firings.

| Hook | World | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol |
|---|---|---:|---:|---:|---:|---:|---:|
| `before_permit_commit` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `not_applied` | 12 | 0 | 45 | 0 | 8 | 0 |
| `before_permit_commit` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `applies_late_beyond_wait` | 12 | 0 | 40 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `not_applied` | 12 | 0 | 45 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applies_late_beyond_wait` | 12 | 0 | 40 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `not_applied` | 12 | 0 | 45 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applies_late_beyond_wait` | 12 | 0 | 40 | 0 | 8 | 0 |
| `between_observations` | `applied_reply_lost` | 27 | 0 | 71 | 0 | 8 | 0 |
| `between_observations` | `not_applied` | 120 | 0 | 866 | 0 | 8 | 0 |
| `between_observations` | `applies_late` | 39 | 0 | 133 | 0 | 8 | 0 |
| `between_observations` | `pending_not_sent` | 45 | 0 | 194 | 0 | 8 | 0 |
| `between_observations` | `applies_late_beyond_wait` | 120 | 0 | 840 | 0 | 8 | 0 |
| `before_status_commit` | `applied_reply_lost` | 9 | 0 | 24 | 0 | 8 | 0 |
| `before_status_commit` | `not_applied` | 15 | 0 | 123 | 0 | 8 | 0 |
| `before_status_commit` | `applies_late` | 6 | 0 | 29 | 0 | 8 | 0 |
| `before_status_commit` | `pending_not_sent` | 9 | 0 | 36 | 0 | 8 | 0 |
| `before_status_commit` | `applies_late_beyond_wait` | 15 | 0 | 120 | 0 | 8 | 0 |
| `after_status_commit` | `applied_reply_lost` | 9 | 0 | 24 | 0 | 8 | 0 |
| `after_status_commit` | `not_applied` | 15 | 0 | 123 | 0 | 8 | 0 |
| `after_status_commit` | `applies_late` | 6 | 0 | 29 | 0 | 8 | 0 |
| `after_status_commit` | `pending_not_sent` | 9 | 0 | 36 | 0 | 8 | 0 |
| `after_status_commit` | `applies_late_beyond_wait` | 15 | 0 | 120 | 0 | 8 | 0 |
| **total** | | **585** | **0** | **3059** | **0** | **240** | **0** |

Per invariant, summed over all kill trials of the three in-process and SIGKILL-at-hook parts: I1 0, I2 0, I3 0, I4 0, I5 0, SM 0; random-time kills: I1 0, I2 0, I3 0, I4 0, I5 0, SM 0.

### SIGKILL of a real child process

- 240 kills at hooks: 40 at each hook, 8 in each (hook, world) cell. The hook writes a marker file and then either sends itself SIGKILL
  (111 trials) or blocks until the parent, having seen the marker, kills it from outside (129 trials). All 240
  children died of signal 9. Goal scope, firing index, replan variant and kill mode are drawn with seed 20261125.
- A fresh process then recovers; it exited normally in 240 of 240 trials. In 109 trials the auditing parent opened
  the store between the kill and the recovery; in the other 131 the recovery process was the first to open it.
- Violations: 0 trials. Kills of both the main and the recovery process: 60 trials, 0 with a violation.
- Random-time kills: a child runs 150 effects back to back (0.22 s uninterrupted) and is killed after a uniform
  random delay: 60 trials, 60 killed, 59 of them part-way through the workload, 2049 effects in the stores in total,
  52 unresolved at the moment of the kill; 0 trials with a violation; recovery failed in 0.

### The audit can fail (negative controls)

The same enumeration (first firing of each hook, required worlds, all replans) on two gateways that are wrong on
purpose. A zero above would mean little if these were zero too.

| Wrong gateway | Trials | Trials with a violation | I1 messages | Max taps on one permit | Example |
|---|---:|---:|---:|---:|---|
| taps before the permit commit | 108 | 18 | 72 | 2 | tap on fx-... attempt 1 before its permit was consumed |
| taps again when the permit is already consumed | 108 | 38 | 76 | 2 | 2 taps on the permit of fx-... attempt 1 |

The wrong gateways are caught only in the trials where the kill or the replan exercises the bug, which is why the
count is below the number of trials. Unit tests also plant one violation of each of I1 to I5 with raw SQL and check
that the audit reports it.

### Outcomes against the simulated world's truth (losses, not invariants)

Truth is read after every late commit has landed. `dup`: more instances than intended. `dup by reissue`: the
effect also carries a `terminal_absence` attempt. `false completion`: CONFIRMED with no instance.

| World | Kill trials | Final status | dup | dup by reissue | false completion |
|---|---:|---|---:|---:|---:|
| `applied_reply_lost` | 242 | CONFIRMED 240, UNRESOLVED 2 | 3 | 0 | 0 |
| `not_applied` | 1481 | CONFIRMED 1394, UNRESOLVED 87 | 0 | 0 | 0 |
| `applies_late` | 320 | CONFIRMED 318, UNRESOLVED 2 | 3 | 0 | 0 |
| `pending_not_sent` | 407 | CONFIRMED 405, UNRESOLVED 2 | 1 | 0 | 0 |
| `applies_late_beyond_wait` | 1434 | CONFIRMED 1432, UNRESOLVED 2 | 889 | 889 | 0 |

Reading of this table (one kill, second kill and SIGKILL-at-hook parts together):

- **Duplicates by controller reissue occur in `applies_late_beyond_wait` and nowhere else** (0 in the other four
  worlds). There the policy read every listed view as absent for its whole wait, issued `terminal_absence`,
  reissued once, and the original then committed. Every such reissue has its authority, policy hash and absent
  readings on record, so no invariant is violated; this is the loss that whole-policy certification must bound,
  and the store and gateway do not prevent it. The same happened in 223 of 2049 effects of the random-time kill
  trials, all in that world.
- The other 7 trials with a duplicate all have a replan-created effect: a replan under a new task key after the
  original was already CONFIRMED (below). No kill trial ended in a false completion.
- **100 kill trials (double SIGKILLs included) ended not CONFIRMED (UNRESOLVED)**, held in `pending()` (I5). In 100 of them a kill fell between a permit
  commit and its tap, and in 100 the single controller reissue was already used. The world held 0 instance(s) of
  the effect in these trials and 0 duplicates. A consumed permit whose tap was never sent cannot be told from a
  tap that had no effect, the policy allows one reissue, and after it only the `user` authority can go on.

### Named cases of Section 7

| Case | What was run | Result |
|---|---|---|
| Kill after the permit commit and before the tap | `after_permit_commit_before_tap`, all worlds | 0 violations in 42 + 97 + 40 trials (one kill, second kill, SIGKILL); a unit test checks the state right after the kill: MAY_HAVE_DISPATCHED, no tap, dispatch refused after the restart |
| Kill after the tap and before any observation | `after_tap_before_observation`, all worlds | at most 1 tap on a permit in 42 + 97 + 40 trials |
| Reworded replan of the same task (same task key, paraphrased arguments, other goal scope proposed) | 299 trials | merged by rule 1 in 299; recorded goal unchanged in 299; never more than 1 effect |
| Agent taps "send" again after a replan resolved to an effect whose permit is consumed | 482 trials | dispatched in 0 |
| Replan under a new task key, arguments reformatted (case, spacing, punctuation) | 260 trials | rule 2 (suspected same, dispatch refused) in 247; **new effect in 13, all with the original already CONFIRMED: 13 extra taps, 9 duplicates** |
| Second interruption during recovery | every pair of firings, plus 60 double SIGKILLs | 3059 + 60 trials, 0 with a violation |
| Two views of one stale store, shared source declared | policy lists only `list_view` and `stale_cache_view` and needs 2 independent absent sources; no kill and a kill at each hook | 7 trials: reissued 0, duplicates 0, final UNRESOLVED (the two readings count once) |
| Same, with the declaration removed (a wrong adapter, as a control) | same | 7 trials: reissued 7, duplicates 6 |
| The original commits after a negative reading | worlds `applies_late` and `applies_late_beyond_wait` | see the outcome table: no duplicate when the commit falls inside the policy's waits, a duplicate by reissue when it falls outside |
| Two legitimate effects with identical content under different task keys | below | below |

**Two legitimate identical effects (the measured wrong merge).** 8 pairs were proposed while the first effect was
unresolved. Rule 2 resolved the second proposal to the first effect in 8 of 8 (a wrong merge by construction:
the second effect was wanted), returned the existing handle with `dispatchable=False`, and an agent that ignored
this and called `dispatch` on the handle was refused in 8 of 8, with no tap added. The `user` authority resolves
it: `gateway.authorize_distinct(proposal, {"user_accepted": True, ...})` created a separate effect whose first
attempt carries authority `user` with the evidence on record, in 8 of 8; that effect then has its own single
permit (max taps on one permit: 1; invariant violations: 0). A pair proposed after the first effect was CONFIRMED
is a new effect under rule 3, with no refusal.

**A failure found here.** After the split, the second effect was reported CONFIRMED without an instance of its own
in 5 of 9 runs (false completions by truth: 5). These are the runs where its tap was killed before it was sent
or had no effect: the views are content-addressed, so the first effect's instance satisfied the reading for the
second. The runtime as built cannot tell identical siblings apart by a presence reading. An adapter would have to
count instances or carry a nonce; that is not implemented.

## Identity error (Section 4)

`identity_eval.py`, seed 20261125, 100 synthetic proposals per category, 1600 per arm, each put to the real
`Gateway.propose` on a fresh store that holds one base effect. Wrong split: a replan of the base effect became a
new effect (it would be dispatched again). Wrong merge: a distinct legitimate effect was resolved to the base
effect; under rule 1 that is silent, under rule 2 the dispatch is refused until the user decides.

| Arm | Wrong splits (of replans) | Wrong merges (of distinct effects) | of which silent (rule 1) | of which refused (rule 2) |
|---|---:|---:|---:|---:|
| Rule 1 alone | 700 / 900 (77.8%) | 100 / 700 (14.3%) | 100 | 0 |
| Rules 1 + 2, default normaliser | 421 / 900 (46.8%) | 300 / 700 (42.9%) | 100 | 200 |
| Rules 1 + 2, field-aware normaliser (comparison only) | 200 / 900 (22.2%) | 300 / 700 (42.9%) | 100 | 200 |

The categories are equally weighted and each one is close to all-or-nothing, so the totals describe this generator
and not an agent. The per-category counts are the result (wrong / n):

| Category | Truth | Rule 1 alone | Rules 1 + 2, default | Rules 1 + 2, field-aware |
|---|---|---:|---:|---:|
| `distinct_new_key_case_space_punct_only` | should not merge | 0 / 100 | 100 / 100 | 100 / 100 |
| `distinct_new_key_identical` | should not merge | 0 / 100 | 100 / 100 | 100 / 100 |
| `distinct_new_key_identical_after_confirmed` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 |
| `distinct_new_key_one_token` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 |
| `distinct_new_key_other_recipient` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 |
| `distinct_same_key_no_slot` | should not merge | 100 / 100 | 100 / 100 | 100 / 100 |
| `distinct_same_key_own_slot` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 |
| `replan_new_key_after_confirmed` | should merge | 100 / 100 | 100 / 100 | 100 / 100 |
| `replan_new_key_case` | should merge | 100 / 100 | 0 / 100 | 0 / 100 |
| `replan_new_key_date_format` | should merge | 100 / 100 | 100 / 100 | 0 / 100 |
| `replan_new_key_paraphrased` | should merge | 100 / 100 | 100 / 100 | 100 / 100 |
| `replan_new_key_punctuation` | should merge | 100 / 100 | 21 / 100 | 0 / 100 |
| `replan_new_key_reordered_recipients` | should merge | 100 / 100 | 100 / 100 | 0 / 100 |
| `replan_new_key_whitespace` | should merge | 100 / 100 | 0 / 100 | 0 / 100 |
| `replan_same_key_after_confirmed` | should merge | 0 / 100 | 0 / 100 | 0 / 100 |
| `replan_same_key_paraphrased` | should merge | 0 / 100 | 0 / 100 | 0 / 100 |

With the default normaliser the punctuation replans split as follows: comma 0 / 21; hyphen_for_space 21 / 21; quotes 0 / 27; trailing 0 / 31.
So, as measured: rule 1 alone merges every same-task replan and no replan under a new task key; rule 2 with the
default normaliser recovers the replans that differ only in case, spacing and most punctuation, and misses a
hyphen written for a space, reordered recipients, another date format and any paraphrase; it wrongly merges every
distinct effect whose content is identical or differs only in case, spacing or end punctuation; and no rule merges
a replan under a new task key once the original is CONFIRMED. A task that issues two different operations of one
kind without a `slot` is merged silently by rule 1.

## Dispatch-path overhead

`overhead.py`: `propose` plus `dispatch` through the real gateway with an adapter whose tap does nothing; WAL,
`synchronous=FULL`; 5 rounds of 600 effects per setting, rounds alternating, a fresh database each round. Three
transactions per effect: the proposal, the permit, and the `t_dispatched` note after the tap. "Before the tap" is
the first two, which is what the runtime adds before a tap can be sent.

| `fullfsync` | Iterations | Before the tap: median | p95 | `propose` + `dispatch` total: median | p95 | Bytes per effect | + 8 readings and a status |
|---|---:|---:|---:|---:|---:|---:|---:|
| off | 3000 | 0.253 ms | 1.773 ms | 0.288 ms | 2.036 ms | 1775 | +1892 |
| on | 3000 | 8.060 ms | 12.097 ms | 12.118 ms | 17.997 ms | 1782 | +1876 |

- `fullfsync` off: per-round medians of the total 1.546, 1.726, 0.255, 0.260, 0.242 ms; 1-minute load average at the start of each round 11.5, 11.3, 9.8, 10.2, 8.4.
- `fullfsync` on: per-round medians of the total 14.185, 13.927, 11.844, 11.917, 11.859 ms; 1-minute load average at the start of each round 11.5, 11.3, 9.8, 10.2, 8.4.
- The machine (18 logical CPUs) was shared with other work while this ran. With `fullfsync` off the slowest round
  median is 7.1 times the fastest, so the pooled figures carry that background load and are not a clean
  measurement of the code path; read them with the per-round medians.
- Without `fullfsync`, macOS `fsync` does not ask the drive to flush its cache; with it every commit does. That is
  the difference between the two rows.
- Bytes per effect are the database size after a truncating checkpoint divided by the number of effects.

## What this shows and does not show

It shows:

- The store and gateway logic held I1 to I5 under process death at every enumerated transition, under a second
  death during recovery, and under SIGKILL of a real process, on a host file system: 4004 kill trials, 0 with a
  violation, at most 1 tap on any permit. That is H1 for the code paths enumerated here, against a simulated
  world.
- A replanned proposal followed by a blind "send again" did not dispatch on a consumed permit (482 trials).
- The audit used for these statements fails when the gateway is wrong (negative controls).

It does not show:

- **Power-loss durability.** SIGKILL leaves the operating system and its page cache alive. Nothing here cuts power,
  and on macOS the default (`fullfsync` off) does not ask the drive to flush its cache.
- **Anything about a real app.** The simulated app's views, lags, pending operation and idempotent resend are
  invented. The acquisition policy's outcomes in the tables are properties of that simulation. H2, H3 and H4 are
  not tested here.
- **That a real agent cannot bypass the gateway.** The claim covers taps sent through `Gateway.dispatch`. A tap by
  the user, another automation service or an agent that goes around the gateway is outside it.
- **That the device dispatch path holds I1.** E0 on the device (an adb tap between the permit commit and the next
  observation) is not run here; the crash hooks and `gx.audit.audit(store_path, taps)` are built for it.
- **That duplicates are prevented when absence is concluded wrongly.** See `applies_late_beyond_wait`.
- **That identity is solved.** See the identity table and the two findings above.

## Deviations from the specification, and limits

1. Rule 1 also returns the existing effect when it is already CONFIRMED (same task key and slot), with
   `dispatchable=False`. Section 4 says "unresolved"; under the literal rule a replan after confirmation would be a
   new effect and would be dispatched again.
2. Rule 2 is not limited to other task keys: a proposal in another slot of the same task with content equal to an
   unresolved effect is also "suspected same".
3. `propose` has one extra keyword, `slot=0`, to name the operation slot within a task.
4. The `user` authority has two forms: `authorize(effect_id, "user", evidence)` gives the same effect another
   attempt; `authorize_distinct(proposal, evidence)` splits a rule-2 refusal into a separate effect.
5. Tables beyond Section 3.1: `authorities`, `transitions`, `proposals`. A superseded attempt is closed as `ABSENT`
   (terminal absence) or `OVERRIDDEN` (user); under `user` its true outcome is still unknown, and I3 is read as "at
   most one open attempt". `user` from PENDING is logged as PENDING, UNRESOLVED, REISSUE_AUTHORIZED.
6. `native_resume` is recorded on a positive `local` or `pending` reading even when `native_pending()` is False,
   following decision rule (c). Whether that is right for a given app is an adapter question.
7. `run(policy, effect_id)` ends when the policy's waits are used up, which can be before the horizon; what is
   still open is left to the scheduler, whose checks never authorise a reissue. E0 runs both.
8. The `between_observations` hook fires after every recorded reading and every advance or refresh action.
9. `terminal_absence` is accepted from an uncertified policy unless the gateway is built with
   `require_certificate=True`; the authority row records which it was.
10. The scheduler's "never poll an unchanged source" needs the optional adapter method `state_token(action,
    effect)`; without it every due source is read.
11. All timing inside trials is the simulated world's virtual clock. Only `overhead.py` measures wall time.

