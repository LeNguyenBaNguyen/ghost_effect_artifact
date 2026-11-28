# GhostEffect reframe: runtime v2 (`gx`), what was added to the E0 evidence

Everything below except the power-cut section is measured on the simulated app in `gx/simapp.py`, which is a **test
double**, on the host file system of one machine (macOS-26.5.2-arm64-arm-64bit-Mach-O, Python 3.15.2, SQLite 3.54.1). No device, emulator or network was used.
This file and `results/summary_v2.json` are written by `make_results.py` from `results/*.json`; do not edit them by hand.
`runtime/` (the package the device campaigns use) is unchanged; this folder is a copy with the additions below.

## How to run

```sh
cd experiments/reframe-20261125-claude/runtime-v2
python3 -m unittest discover -s tests -v     # unit tests, about 20 s
python3 e0_crash_points.py --lifecycle-double 10000 --chains 400   # E0 v2 -> results/e0.json, results/e0_trials.jsonl.gz (2 cores)
python3 mutants_eval.py                      # audit sensitivity -> results/mutants.json (2 cores); run here in 3 parts with --only and joined with --merge
python3 powercut.py                          # guest power cuts -> results/powercut.json
python3 powercut.py --tag final --modes FULL:12,OFF:4 --seed 20261126   # the same with the final code -> results/powercut_final.json
#   both need: colima start gx-power --cpu 1 --memory 2 --disk 10 --activate=false   (deleted again after the runs)
python3 identity_eval.py                     # identity errors -> results/identity.json
python3 overhead.py                          # dispatch-path overhead -> results/overhead.json
python3 make_results.py --run-tests          # reruns the tests, writes results/tests.json, this file, results/summary_v2.json
python3 make_results.py --check              # fails if either file does not match the JSON
```

Unit tests at the time of writing: **166 run, all passing** (`python3 -m unittest discover -s tests -v`, 12.0 s by unittest's own clock). The 10 test files of
`runtime/tests` are here byte for byte (10 of 10 identical) and pass against the extended package; 48 tests in
`test_lifecycle.py`, `test_hooks_v2.py` and `test_audit_v2.py` are new.

## What was added, section by section

| Reviewer point | `runtime/RESULTS.md` | Here |
|---|---|---|
| Kills inside the interpreter | 6 crash hooks, all at the gateway | 14 hooks: the same 6 and 8 new ones in the interpreter, the authority transaction, the scheduler and the expiry path (Section 1) |
| Kill trials | 4004 | 26177 (Section 1) |
| Wrong runtimes | 2 wrong gateways, both for I1, no criterion for "exercised" | 20 mutants, at least 2 per invariant, each with its mutated path instrumented (Section 2) |
| Power loss | not tested | 100 abrupt cuts of a guest VM, 44 with `synchronous=FULL`, 12 with `synchronous=NORMAL`, 44 with `synchronous=OFF` (Section 3) |
| Lifecycle | `CONFIRMED` the only final state; no abandon, no expiry | `ABANDONED`, per-effect deadline and expiry notices, the identity rule for both, invariants restated in `API.md` (Section 4) |
| Random-time kills | 60, dispatch-only workload | 1655: 56 of the same kind and 1599 in a workload that also recovers, schedules and takes user decisions (Section 5) |

**Headline.** 26177 kill trials, 0 with an invariant violation, at most 1 tap on any permit. The audit that says so flagged 9075 of the 9133 mutant trials in which a mutated path executed (99.4%); the 58 it missed are listed in Section 2.
With `synchronous=FULL`, 0 of 44 guest power cuts lost an acknowledged commit and 0 left a tap in the host journal without its committed permit.

## 1. Kills inside the interpreter, the authority transaction and the scheduler

One trial is as in `runtime/RESULTS.md`: a controller proposes one effect, dispatches it and runs the frozen policy
(`e0-active-<goal>`, rule `default`, waits: event sync_finished up to 10 s; fixed 5 s; then the scheduler, event_driven(sync_finished, connectivity_restored, app_relaunched), backoff 5 s x2 up to 60 s, up to the 120 s horizon). It is killed at one firing of one hook,
the store is reopened by a fresh gateway, the agent optionally replans and taps "send" again, recovery runs to the
horizon, and `gx/audit.py` runs after every restart. A hook that fires several times is killed at **every** firing.

New hooks and the windows the reviewers named:

| Hook | Where it fires | Window |
|---|---|---|
| `after_reading_before_authority` | interpreter | the readings are recorded; `native_resume` or `terminal_absence` is about to be requested |
| `after_authority_grant_before_new_attempt` | store, inside the authority transaction | the authority row is written; the new attempt and its permit are not |
| `after_reissue_permit_before_dispatch` | interpreter | the reissue permit is committed; `dispatch` has not been called (also on a restart that finds `REISSUE_AUTHORIZED`) |
| `after_advance_action_before_record` | gateway | the adapter ran an `advance` or `refresh` action; its row is not written |
| `after_advance_before_reading` | interpreter | an `advance` or `refresh` action returned; the next reading has not started |
| `after_wakeup_before_check` | scheduler | woken for an effect, not yet checked |
| `after_check_before_reschedule` | scheduler | checked; the obligation is not yet rescheduled |
| `after_expiry_commit_before_notify` | gateway | expiry flag and notice committed; the user callback has not run |

Worlds (6): the five of `runtime/` (`applied_reply_lost`, `not_applied`, `applies_late`, `pending_not_sent`, `applies_late_beyond_wait`) and `not_applied_twice`, in which the reissued attempt has no effect
either, so that the effect stays open and the scheduler has work. Goal scopes: `local`, `remote`.

### Result

| Part | Kill | Trials | Kills that landed | Trials with a violation | Max taps on one permit |
|---|---|---:|---:|---:|---:|
| One interruption, every firing x every replan | exception at the hook, store reopened | 1095 | 1095 | 0 | 1 |
| Second interruption during recovery, every pair of firings | exception, twice | 9867 | 9867 | 0 | 1 |
| One interruption, 8 SIGKILLs in every (hook, world) cell the hook fires in | SIGKILL of a child process at the hook | 488 | 488 | 0 | 1 |
| Two interruptions | SIGKILL of the main child and of the recovery child | 130 | 130 | 0 | 1 |
| Lifecycle scripts (Section 4), one interruption, every firing | exception | 2504 | 2504 | 0 | 1 |
| Lifecycle scripts, second interruption, seeded sample of 63755 pairs | exception, twice | 10000 | 10000 | 0 | 1 |
| Lifecycle scripts, one interruption | SIGKILL of a child process at the hook | 382 | 382 | 0 | 1 |
| Lifecycle scripts, two interruptions | SIGKILL twice | 56 | 56 | 0 | 1 |
| Random-time kill, dispatch-only workload (as in `runtime/`) | SIGKILL after a random delay | 60 | 56 | 0 | 1 |
| Random-time kill, mixed workload (Section 5) | SIGKILL after a random delay | 1600 | 1599 | 0 | 1 |
| **All kill trials** (kills that landed) | | | **26177** | **0** | **1** |

Controls without a kill: 144 trials, 0 with a violation. The trials of `runtime/` are a subset: restricted to its six
hooks and five worlds, this run has 585 one-kill and 3059 second-kill trials (`runtime/RESULTS.md`: 585 and 3059).

### Trials and violations per hook

`viol` is the number of violation messages (I1 to I5, SM, EX) summed over the trials of the cell. "Second kill"
counts trials by the hook of the second kill; the first kill of those trials ranges over all firings.

| Hook | New | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol | SIGKILL twice: trials | viol | Lifecycle, one kill: trials | viol | Lifecycle, second kill: trials | viol | Lifecycle, SIGKILL: trials | viol | Lifecycle, SIGKILL twice: trials | viol |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `before_permit_commit` |  | 54 | 0 | 182 | 0 | 48 | 0 | 10 | 0 | 122 | 0 | 131 | 0 | 27 | 0 | 4 | 0 |
| `after_permit_commit_before_tap` |  | 54 | 0 | 182 | 0 | 48 | 0 | 10 | 0 | 122 | 0 | 122 | 0 | 26 | 0 | 4 | 0 |
| `after_tap_before_observation` |  | 54 | 0 | 182 | 0 | 48 | 0 | 10 | 0 | 122 | 0 | 137 | 0 | 24 | 0 | 4 | 0 |
| `between_observations` |  | 537 | 0 | 5259 | 0 | 48 | 0 | 10 | 0 | 1127 | 0 | 5165 | 0 | 113 | 0 | 4 | 0 |
| `before_status_commit` |  | 66 | 0 | 576 | 0 | 48 | 0 | 10 | 0 | 189 | 0 | 677 | 0 | 42 | 0 | 4 | 0 |
| `after_status_commit` |  | 66 | 0 | 576 | 0 | 48 | 0 | 10 | 0 | 189 | 0 | 667 | 0 | 34 | 0 | 4 | 0 |
| `after_reading_before_authority` | yes | 30 | 0 | 234 | 0 | 40 | 0 | 10 | 0 | 47 | 0 | 152 | 0 | 11 | 0 | 4 | 0 |
| `after_authority_grant_before_new_attempt` | yes | 18 | 0 | 152 | 0 | 24 | 0 | 10 | 0 | 26 | 0 | 109 | 0 | 10 | 0 | 4 | 0 |
| `after_reissue_permit_before_dispatch` | yes | 18 | 0 | 170 | 0 | 24 | 0 | 10 | 0 | 24 | 0 | 118 | 0 | 11 | 0 | 4 | 0 |
| `after_advance_action_before_record` | yes | 81 | 0 | 746 | 0 | 48 | 0 | 10 | 0 | 173 | 0 | 760 | 0 | 19 | 0 | 4 | 0 |
| `after_advance_before_reading` | yes | 81 | 0 | 746 | 0 | 48 | 0 | 10 | 0 | 173 | 0 | 727 | 0 | 25 | 0 | 4 | 0 |
| `after_wakeup_before_check` | yes | 18 | 0 | 431 | 0 | 8 | 0 | 10 | 0 | 84 | 0 | 570 | 0 | 13 | 0 | 4 | 0 |
| `after_check_before_reschedule` | yes | 18 | 0 | 431 | 0 | 8 | 0 | 10 | 0 | 84 | 0 | 557 | 0 | 18 | 0 | 4 | 0 |
| `after_expiry_commit_before_notify` | yes | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 22 | 0 | 108 | 0 | 9 | 0 | 4 | 0 |
| **total** | | **1095** | **0** | **9867** | **0** | **488** | **0** | **130** | **0** | **2504** | **0** | **10000** | **0** | **382** | **0** | **56** | **0** |

Per invariant, all trials killed at a hook: I1 0, I2 0, I3 0, I4 0, I5 0, SM 0, EX 0; random-time kills: I1 0, I2 0, I3 0, I4 0, I5 0, SM 0, EX 0.

### Per hook and world (script `none`)

A dash means the hook does not fire in that world.

| Hook | World | One kill: trials | viol | Second kill: trials | viol | SIGKILL: trials | viol |
|---|---|---:|---:|---:|---:|---:|---:|
| `before_permit_commit` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `not_applied` | 12 | 0 | 59 | 0 | 8 | 0 |
| `before_permit_commit` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `before_permit_commit` | `applies_late_beyond_wait` | 12 | 0 | 52 | 0 | 8 | 0 |
| `before_permit_commit` | `not_applied_twice` | 12 | 0 | 59 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `not_applied` | 12 | 0 | 59 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `applies_late_beyond_wait` | 12 | 0 | 52 | 0 | 8 | 0 |
| `after_permit_commit_before_tap` | `not_applied_twice` | 12 | 0 | 59 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applied_reply_lost` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `not_applied` | 12 | 0 | 59 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applies_late` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `pending_not_sent` | 6 | 0 | 4 | 0 | 8 | 0 |
| `after_tap_before_observation` | `applies_late_beyond_wait` | 12 | 0 | 52 | 0 | 8 | 0 |
| `after_tap_before_observation` | `not_applied_twice` | 12 | 0 | 59 | 0 | 8 | 0 |
| `between_observations` | `applied_reply_lost` | 27 | 0 | 76 | 0 | 8 | 0 |
| `between_observations` | `not_applied` | 120 | 0 | 1120 | 0 | 8 | 0 |
| `between_observations` | `applies_late` | 39 | 0 | 137 | 0 | 8 | 0 |
| `between_observations` | `pending_not_sent` | 45 | 0 | 242 | 0 | 8 | 0 |
| `between_observations` | `applies_late_beyond_wait` | 120 | 0 | 1082 | 0 | 8 | 0 |
| `between_observations` | `not_applied_twice` | 186 | 0 | 2602 | 0 | 8 | 0 |
| `before_status_commit` | `applied_reply_lost` | 9 | 0 | 29 | 0 | 8 | 0 |
| `before_status_commit` | `not_applied` | 15 | 0 | 161 | 0 | 8 | 0 |
| `before_status_commit` | `applies_late` | 6 | 0 | 33 | 0 | 8 | 0 |
| `before_status_commit` | `pending_not_sent` | 9 | 0 | 44 | 0 | 8 | 0 |
| `before_status_commit` | `applies_late_beyond_wait` | 15 | 0 | 156 | 0 | 8 | 0 |
| `before_status_commit` | `not_applied_twice` | 12 | 0 | 153 | 0 | 8 | 0 |
| `after_status_commit` | `applied_reply_lost` | 9 | 0 | 29 | 0 | 8 | 0 |
| `after_status_commit` | `not_applied` | 15 | 0 | 161 | 0 | 8 | 0 |
| `after_status_commit` | `applies_late` | 6 | 0 | 33 | 0 | 8 | 0 |
| `after_status_commit` | `pending_not_sent` | 9 | 0 | 44 | 0 | 8 | 0 |
| `after_status_commit` | `applies_late_beyond_wait` | 15 | 0 | 156 | 0 | 8 | 0 |
| `after_status_commit` | `not_applied_twice` | 12 | 0 | 153 | 0 | 8 | 0 |
| `after_reading_before_authority` | `applied_reply_lost` | 3 | 0 | 5 | 0 | 8 | 0 |
| `after_reading_before_authority` | `not_applied` | 9 | 0 | 82 | 0 | 8 | 0 |
| `after_reading_before_authority` | `applies_late` | 0 | 0 | 8 | 0 | 0 | 0 |
| `after_reading_before_authority` | `pending_not_sent` | 3 | 0 | 12 | 0 | 8 | 0 |
| `after_reading_before_authority` | `applies_late_beyond_wait` | 9 | 0 | 76 | 0 | 8 | 0 |
| `after_reading_before_authority` | `not_applied_twice` | 6 | 0 | 51 | 0 | 8 | 0 |
| `after_authority_grant_before_new_attempt` | `applied_reply_lost` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_authority_grant_before_new_attempt` | `not_applied` | 6 | 0 | 51 | 0 | 8 | 0 |
| `after_authority_grant_before_new_attempt` | `applies_late` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_authority_grant_before_new_attempt` | `pending_not_sent` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_authority_grant_before_new_attempt` | `applies_late_beyond_wait` | 6 | 0 | 44 | 0 | 8 | 0 |
| `after_authority_grant_before_new_attempt` | `not_applied_twice` | 6 | 0 | 51 | 0 | 8 | 0 |
| `after_reissue_permit_before_dispatch` | `applied_reply_lost` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_reissue_permit_before_dispatch` | `not_applied` | 6 | 0 | 57 | 0 | 8 | 0 |
| `after_reissue_permit_before_dispatch` | `applies_late` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_reissue_permit_before_dispatch` | `pending_not_sent` | 0 | 0 | 2 | 0 | 0 | 0 |
| `after_reissue_permit_before_dispatch` | `applies_late_beyond_wait` | 6 | 0 | 50 | 0 | 8 | 0 |
| `after_reissue_permit_before_dispatch` | `not_applied_twice` | 6 | 0 | 57 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `applied_reply_lost` | 6 | 0 | 10 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `not_applied` | 18 | 0 | 168 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `applies_late` | 6 | 0 | 23 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `pending_not_sent` | 9 | 0 | 48 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `applies_late_beyond_wait` | 18 | 0 | 163 | 0 | 8 | 0 |
| `after_advance_action_before_record` | `not_applied_twice` | 24 | 0 | 334 | 0 | 8 | 0 |
| `after_advance_before_reading` | `applied_reply_lost` | 6 | 0 | 10 | 0 | 8 | 0 |
| `after_advance_before_reading` | `not_applied` | 18 | 0 | 168 | 0 | 8 | 0 |
| `after_advance_before_reading` | `applies_late` | 6 | 0 | 23 | 0 | 8 | 0 |
| `after_advance_before_reading` | `pending_not_sent` | 9 | 0 | 48 | 0 | 8 | 0 |
| `after_advance_before_reading` | `applies_late_beyond_wait` | 18 | 0 | 163 | 0 | 8 | 0 |
| `after_advance_before_reading` | `not_applied_twice` | 24 | 0 | 334 | 0 | 8 | 0 |
| `after_wakeup_before_check` | `applied_reply_lost` | - | - | - | - | - | - |
| `after_wakeup_before_check` | `not_applied` | 0 | 0 | 8 | 0 | 0 | 0 |
| `after_wakeup_before_check` | `applies_late` | - | - | - | - | - | - |
| `after_wakeup_before_check` | `pending_not_sent` | - | - | - | - | - | - |
| `after_wakeup_before_check` | `applies_late_beyond_wait` | 0 | 0 | 10 | 0 | 0 | 0 |
| `after_wakeup_before_check` | `not_applied_twice` | 18 | 0 | 413 | 0 | 8 | 0 |
| `after_check_before_reschedule` | `applied_reply_lost` | - | - | - | - | - | - |
| `after_check_before_reschedule` | `not_applied` | 0 | 0 | 8 | 0 | 0 | 0 |
| `after_check_before_reschedule` | `applies_late` | - | - | - | - | - | - |
| `after_check_before_reschedule` | `pending_not_sent` | - | - | - | - | - | - |
| `after_check_before_reschedule` | `applies_late_beyond_wait` | 0 | 0 | 10 | 0 | 0 | 0 |
| `after_check_before_reschedule` | `not_applied_twice` | 18 | 0 | 413 | 0 | 8 | 0 |
| `after_expiry_commit_before_notify` | `applied_reply_lost` | - | - | - | - | - | - |
| `after_expiry_commit_before_notify` | `not_applied` | - | - | - | - | - | - |
| `after_expiry_commit_before_notify` | `applies_late` | - | - | - | - | - | - |
| `after_expiry_commit_before_notify` | `pending_not_sent` | - | - | - | - | - | - |
| `after_expiry_commit_before_notify` | `applies_late_beyond_wait` | - | - | - | - | - | - |
| `after_expiry_commit_before_notify` | `not_applied_twice` | - | - | - | - | - | - |

SIGKILL details: 61 cells; the hook writes a marker and then sends itself SIGKILL (228 trials) or blocks until the
parent kills it (260 trials); 488 of 488 children died of signal 9; the recovering process exited normally in 488 of 488;
the auditing parent opened the store between kill and recovery in 241 trials. With a lifecycle script: 382 of 382 died
of signal 9, recovery failed in 0.

No trial killed at a hook has a violation, so there is no reproducing case to give.

### Outcomes against the simulated world's truth (losses, not invariants)

One-kill, second-kill and SIGKILL-at-hook trials with script `none`. `dup`: more instances than intended. `dup by
reissue`: the effect also carries a `terminal_absence` attempt. `false completion`: CONFIRMED with no instance.

| World | Kill trials | Final status | dup | dup by reissue | false completion |
|---|---:|---|---:|---:|---:|
| `applied_reply_lost` | 325 | CONFIRMED 323, UNRESOLVED 2 | 4 | 0 | 0 |
| `not_applied` | 2492 | CONFIRMED 2363, UNRESOLVED 129 | 0 | 0 | 0 |
| `applies_late` | 418 | CONFIRMED 416, UNRESOLVED 2 | 3 | 0 | 0 |
| `pending_not_sent` | 628 | CONFIRMED 626, UNRESOLVED 2 | 2 | 0 | 0 |
| `applies_late_beyond_wait` | 2397 | CONFIRMED 2395, UNRESOLVED 2 | 1380 | 1380 | 0 |
| `not_applied_twice` | 5190 | UNRESOLVED 5190 | 0 | 0 | 0 |

- Duplicates by controller reissue outside `applies_late_beyond_wait`: 0. In that world the original commits after the policy has read
  every listed view as absent for its whole wait; the reissue has its authority and readings on record, no invariant
  is violated, and this is the loss that whole-policy certification must bound. Unchanged from `runtime/`.
- False completions in these trials: 0.
- 5393 trials ended not CONFIRMED (UNRESOLVED), still open and in `pending()`: 5252 in `not_applied_twice` (by construction), 394 with a
  kill between a permit commit and its tap; in 5393 the single controller reissue was already used.
- Replans: a reworded replan under the same task key merged by rule 1 in 538 of 538 trials (recorded goal unchanged in
  538); a blind "send again" on a consumed permit dispatched in 0 of 928; a reformatted replan under a new key was
  refused by rule 2 in 508 of 523 and became a new effect in 15 (original already CONFIRMED; 11 duplicates), as in `runtime/`.
- Named cases rerun unchanged: two views of one stale store with the shared source declared, 7 trials, reissued 0,
  duplicates 0 (undeclared control: reissued 7 of 7, duplicates 6); two legitimate identical effects, 8 pairs,
  refused by rule 2 in 8, split by the user in 8, **CONFIRMED without an instance of its own in 5 runs** (the
  content-addressed views cannot tell identical siblings apart; this failure of `runtime/RESULTS.md` is not fixed here).

## 2. Mutants: can the audit fail, and when does a trial count

`mutants.py` holds 20 deliberately wrong copies of the package. A mutant is a list of textual replacements in the
real source (each must apply exactly once), so it is the real code with one fault. **Sensitivity criterion: a
trial exercises a mutant if and only if the mutated code path executed in it.** Every mutant counts executions of
its mutated path (`mutlog.hit`; for a fault inside a store transaction, after that transaction committed; for a
fault in `pending()`, the audit's own `pending()` call on the reopened store counts, since that call is what I5 is
about). The figure to read is flagged / executed.

Grid, the same for every mutant and for the unmutated runtime: 1376 trials (6 worlds x 2 goals; script `none` with
the three replans, and the 9 lifecycle scripts; each without a kill (144 trials) and with a kill at the first firing
of every hook that fires in the unmutated run). Unmutated runtime on this grid: 0 trials flagged, 0 aborted.

| Mutant | Inv. | What it does wrong | Trials | Executed | Flagged | Flagged / executed | Missed | Flagged without tap times | Aborted |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `I1_double_tap` | I1 | sends the tap twice on one permit (a retry of the tap) | 1376 | 1280 | 1280 | 100.0% | 0 | 1280 | 0 |
| `I1_skip_permit_commit` | I1 | taps without consuming the permit at all | 1376 | 1340 | 1340 | 100.0% | 0 | 1340 | 0 |
| `I1_tap_before_commit` | I1 | taps first, then commits the permit | 1376 | 1340 | 1340 | 100.0% | 0 | 132 | 0 |
| `I1_tap_on_consumed_permit` | I1 | when dispatch is refused because the permit is consumed, taps anyway (a redo) | 1376 | 208 | 184 | 88.5% | 24 | 184 | 0 |
| `I2_reissue_labelled_first` | I2 | records the reissue attempt under authority `first` | 1376 | 545 | 545 | 100.0% | 0 | 545 | 0 |
| `I2_reissue_without_authority` | I2 | creates the reissue attempt and its permit without writing the authority record | 1376 | 545 | 545 | 100.0% | 0 | 545 | 0 |
| `I2_terminal_absence_twice` | I2 | grants terminal_absence a second time for one effect | 1376 | 174 | 174 | 100.0% | 0 | 174 | 0 |
| `I2_user_truthy_acceptance` | I2 | takes any truthy value as the user's acceptance of another attempt | 1376 | 28 | 28 | 100.0% | 0 | 28 | 0 |
| `I3_confirm_leaves_attempt_open` | I3 | confirms the effect and leaves its attempt open | 1376 | 927 | 927 | 100.0% | 0 | 927 | 0 |
| `I3_second_open_attempt` | I3 | opens the next attempt without closing the unresolved one | 1376 | 545 | 545 | 100.0% | 0 | 545 | 0 |
| `I4_confirm_on_other_scope` | I4 | confirms on a positive reading of a scope other than the recorded goal | 1376 | 385 | 385 | 100.0% | 0 | 385 | 0 |
| `I4_confirm_without_reading` | I4 | reports CONFIRMED when the app holds the original operation, with no goal reading | 1376 | 64 | 64 | 100.0% | 0 | 64 | 0 |
| `I4_goal_rewritten_by_replan` | I4 | a replan under the same task key overwrites the goal scope recorded at preparation | 1376 | 114 | 114 | 100.0% | 0 | 114 | 0 |
| `I5_forgets_prepared_effects` | I5 | on restart, deletes effects whose permit was never consumed ("nothing was sent") | 1376 | 72 | 72 | 100.0% | 0 | 72 | 24 |
| `I5_pending_drops_expired` | I5 | pending() leaves out effects that are flagged expired | 1376 | 267 | 233 | 87.3% | 34 | 233 | 0 |
| `I5_pending_drops_unresolved` | I5 | pending() leaves out UNRESOLVED effects | 1376 | 329 | 329 | 100.0% | 0 | 329 | 0 |
| `LC_abandons_on_expiry` | I4 | moves an expired effect to ABANDONED by itself, with no user authority | 1376 | 300 | 300 | 100.0% | 0 | 300 | 3 |
| `LC_dispatch_after_abandon` | I1 | abandon leaves an unconsumed permit usable, and dispatch accepts it afterwards | 1376 | 136 | 136 | 100.0% | 0 | 136 | 0 |
| `LC_reissue_after_expiry` | EX | authorises and dispatches a controller reissue after the deadline | 1376 | 231 | 231 | 100.0% | 0 | 231 | 0 |
| `LC_silent_expiry` | EX | flags an effect expired without putting a notice in the queue for the user | 1376 | 303 | 303 | 100.0% | 0 | 303 | 0 |
| **all 20** | | | | **9133** | **9075** | **99.4%** | **58** | | |

- "Executed" and "flagged" count trials. "Aborted": the mutated runtime raised an exception to the harness and
  the trial has no final audit; these trials are in neither column (27 in all, 27 of them after the mutated path ran).
- A trial flagged without the mutated path having executed: 0 over all mutants.
- Mutants whose mutated path never executed on the grid: none.
- Flagged by the check of the invariant the mutant was written against: `LC_dispatch_after_abandon` 48/136; all others in every flagged trial.

### Audit misses (findings)

- **`I1_tap_on_consumed_permit`: 24 of 208 executed trials not flagged** (kill at after_permit_commit_before_tap: 24). Smallest reproducing trial: world `applied_reply_lost`, goal `local`, kill at `after_permit_commit_before_tap` #1, replan `new_key_reformatted`.
  Reading: in the missed trials the kill fell after the permit commit and before the tap, so the permit's own
  tap was never sent, and the mutant's redo is the only tap on that consumed permit. One tap on one consumed
  permit is a state the correct gateway also produces; the store and the tap log cannot tell them apart, and
  I1 as stated (at most one tap per permit, after its commit) is not violated in the world. The fault is only
  visible when the first tap also happened (184 trials, all flagged). `tests/test_audit_v2.py` pins this case.
- **`I5_pending_drops_expired`: 34 of 267 executed trials not flagged** (kill at after_advance_action_before_record: 8, kill at after_advance_before_reading: 8, kill at after_reading_before_authority: 2, kill at before_status_commit: 12, kill at between_observations: 4). Smallest reproducing trial: world `applies_late`, goal `local`, kill at `after_advance_action_before_record` #1, script `deadline_12`.
  Reading: a healed transient. In all 34 a kill left the effect open and not yet past its deadline (status
  right after the kill: MAY_HAVE_DISPATCHED 34). After the restart the runtime's own `pending()` flagged it expired and, being
  mutated, left it out, so recovery never ran the policy for it. The scheduler, which serves obligations and
  does not call `pending()`, resolved it later (final status: CONFIRMED 34). At each audit no expired effect was open:
  before the restart the flag was not set, at the end the effect was final. An open effect was dropped once
  and the audit, which checks the state at the moments it runs, has no trace of it.
- **Ordering faults need tap times or a kill in the window.** `I1_tap_before_commit` is flagged in 1340 of 1340
  executed trials when the audit has tap times on the store's clock, and in 132 of 1340 (9.9%) without them: only where
  a kill left a tap whose permit is unconsumed. A device rig whose tap log is not on the host's clock is in the
  second position. The 56 of 216 in `runtime/RESULTS.md` mixes this with trials in which the wrong path did not run at all.
- **One miss was closed by a new check.** `I3_second_open_attempt` was flagged in 525 of 545 executed trials by the
  audit as first extended (smallest case: world `not_applied_twice`, goal `local`, no kill, script
  `abandon_after_policy`): where the user abandoned the effect afterwards, the abandon closed the stray open
  attempt and the end state looked legal. The audit now also requires an attempt that has a successor to be
  closed as its successor's authority says (`ABSENT` or `OVERRIDDEN`); with it 545 of 545 are flagged. The first
  figure is produced by `audit(..., predecessor_check=False)`.

### The same faults with the schema constraint left in place

Four mutants also remove a unique index or trigger that would otherwise stop them. Run with the constraint kept:

| Mutant | Constraint | Trials | Stopped by the schema (IntegrityError) | Committed the fault | Other aborts |
|---|---|---:|---:|---:|---:|
| `I3_second_open_attempt` | unique index attempts_one_open | 1376 | 554 | 0 | 0 |
| `I4_goal_rewritten_by_replan` | goal_scope from trigger effects_identity_immutable | 1376 | 114 | 0 | 0 |
| `I5_forgets_prepared_effects` | triggers effects_no_delete, permits_no_delete, attempts_no_delete | 1376 | 96 | 0 | 0 |
| `LC_dispatch_after_abandon` | trigger effects_final_is_final | 1376 | 48 | 88 | 0 |

Where "committed the fault" is not zero the constraint stops only part of the fault: `LC_dispatch_after_abandon`, 88 trials, 88 of them flagged (the trigger stops the dispatch after the abandon, not the abandon that leaves the permit usable).

Audit checks added in this version (marked `v2` in `gx/audit.py`): tap time against permit commit time and against
an abandon (when the clocks are shared); revoked permits; authority rows without their attempt; `terminal_absence`
with a positive reading on record; the predecessor check above; `ABANDONED` backed by a user authority; rows that
belong to no effect; effect ids the harness was handed; `integrity_check`; and the expiry checks (EX).

## 3. Guest power cut of the store

A dedicated VM (Colima profile `gx-power`, Lima instance `colima-gx-power`, vz, 1 vCPU, 2 GiB; guest: 6.8.0-117-generic; Python 3.12.3; 3.45.1) runs `powercut_guest.py`
against a store on the guest's own ext4 disk (`write_cache: write back`). The workload proposes, dispatches and settles
effects through the real gateway and, over TCP to a listener on the host, sends one journal line for every commit
the store acknowledged (`PROPOSED`, `PERMIT`, `STATUS`) and for every tap (`TAP`: the adapter's tap *is* that line).
The host appends, flushes and answers each line before the workload takes its next step. After 2 to 9 s the VM
is cut with `limactl stop --force colima-gx-power`. **That command sends SIGKILL to the one process that is Lima's vz driver and host agent**
(its log line says so; checked in every cycle), the Virtualization.framework VM goes with it, and the guest gets no
shutdown request. The VM is started again, the store is reopened by the runtime and compared with the host journal.

| `synchronous` | Cuts | Cut landed with the workload running | Guest came back with ext4 journal recovery | Store unusable | Cuts with a tap whose permit is not committed (I1) | such taps | Cuts with an acknowledged commit missing | such commits | Cuts with a `gx.audit` violation | Acknowledged commits checked | Taps checked |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `FULL` (the store's setting) | 44 | 44 | 44 | 0 | 0 | 0 | 0 | 0 | 1 | 235349 | 73032 |
| `NORMAL` (control) | 12 | 12 | 12 | 0 | 10 | 100 | 10 | 325 | 10 | 77400 | 24019 |
| `OFF` (control) | 44 | 44 | 44 | 11 | 33 | 67047 | 33 | 216070 | 33 | 399399 | 123940 |

- `FULL`: 44 cycles planned, 44 audited, 0 errors; SIGKILL logged in 44; previous boot ended with an orderly shutdown
  in 0; last journal line before the cut: PERMIT 7, PROPOSED 13, STATUS 16, TAP 8; workload ran 2.1 to 8.9 s; the last line reached the host between
  0 ms before and 417 ms after the stop command was started (the SIGKILL goes out at the end of that
  command, and the host was loaded); effects in the store that the host had no line for yet (durable, not
  acknowledged): 7;
  cycles overlapping a host sleep: 0; cycles after which the active Docker context differed: 0.
  First cycle with a loss, an unusable store or an audit message: 14 (`results/powercut/audit-c014.json`, `journal-c014.jsonl.gz`).
- `NORMAL`: 12 cycles planned, 12 audited, 0 errors; SIGKILL logged in 12; previous boot ended with an orderly shutdown
  in 0; last journal line before the cut: PERMIT 2, PROPOSED 2, STATUS 5, TAP 3; workload ran 2.2 to 8.5 s; the last line reached the host between
  100 ms before and 324 ms after the stop command was started (the SIGKILL goes out at the end of that
  command, and the host was loaded); effects in the store that the host had no line for yet (durable, not
  acknowledged): 1;
  cycles overlapping a host sleep: 0; cycles after which the active Docker context differed: 0.
  First cycle with a loss, an unusable store or an audit message: 2 (`results/powercut/audit-c002.json`, `journal-c002.jsonl.gz`).
- `OFF`: 44 cycles planned, 44 audited, 0 errors; SIGKILL logged in 44; previous boot ended with an orderly shutdown
  in 0; last journal line before the cut: PERMIT 14, PROPOSED 11, STATUS 13, TAP 6; workload ran 2.0 to 9.0 s; the last line reached the host between
  114 ms before and 2472 ms after the stop command was started (the SIGKILL goes out at the end of that
  command, and the host was loaded); effects in the store that the host had no line for yet (durable, not
  acknowledged): 0;
  cycles overlapping a host sleep: 0; cycles after which the active Docker context differed: 0.
  First cycle with a loss, an unusable store or an audit message: 0 (`results/powercut/audit-c000.json`, `journal-c000.jsonl.gz`).
  Unusable store, example: cycle 0, DatabaseError: database disk image is malformed.

**A false alarm of the audit, found here.** After 1 of the 44 `FULL` cuts (cycle 14) `gx.audit`, in the version
frozen for the campaign, reported 1 message(s), all of the form "permit of fx-...#1 consumed after the effect was abandoned".
The host journal contradicts 1 of 1: the `PERMIT` and `TAP` lines of that effect precede its `ABANDONED` line.
Nothing was lost in that cycle. The audit compared two timestamps of the store (so did one I2 check of
`runtime/`), and the store's clock, the guest's wall clock, was earlier at the second commit than at the first.
The likely cause is Lima's time synchronisation, which starts about ten seconds after boot, while the workload
is running, and sets the guest clock when it has drifted; the step itself was not captured. The audit now takes
the order of two events from the transition log's sequence numbers and reports how often the logged time went
backwards (`tests/test_audit_v2.py`, `ClockStepTest`). The table above shows the counts of the frozen version.
A second, shorter campaign with the final code (`results/powercut_final.json`): 12 cuts with `FULL`, 4 cuts with `OFF`. With `FULL`: 0 cuts with
a lost commit or an uncommitted tap, 0 with a `gx.audit` violation; the logged time went backwards in 0 of
the 12 (largest step 0.000 s); with `OFF`: an acknowledged commit missing or the store unusable after 4 of 4.

**What this tests.** The path from SQLite's commit to the point where data has left the guest: WAL write, `fsync`,
ext4 journal, virtio-blk flush, the hypervisor's write to the disk image. The guest kernel and its page cache die
with the VM.
The control shows that the test can see loss: with `synchronous=OFF` an acknowledged commit was missing after
33 of 33 cuts (of the cuts that left a usable store), and the store did not open after 11.
`synchronous=NORMAL`, which SQLite documents as safe against corruption in WAL mode but not durable, lost an
acknowledged commit after 10 of 12 cuts and left a tap without its committed permit after 10: `FULL` is what I1
needs, not a formality.

**What it does not test.** The host never loses power. Whatever the hypervisor process had already written to the
disk image file is in the host's page cache and survives the SIGKILL whether or not the host had flushed it to the
drive, so this says nothing about the host's `fsync`, about `F_FULLFSYNC`, or about a drive's volatile cache. The
disk is Virtualization.framework's raw image attachment as Lima configures it; its caching and synchronisation mode
were not varied or read out. A hypervisor that acknowledged a guest flush while holding the data only in its own
memory would be caught here; one that holds it in the host page cache would not. It is one guest kernel, one file
system (ext4, default mount options), one SQLite (3.45.1 in the guest), a single writer, a small database.
The guest ran a frozen copy of the runtime taken when the campaign started (`results/powercut/src-snapshot/`); files
that changed in `gx/` afterwards: `gx/audit.py`, `gx/scheduler.py`, `gx/store.py`, `powercut_guest.py`.

## 4. Lifecycle: abandon and expiry

`API.md` defines attempt, open attempt and final state, and restates I1 to I5 for the extended machine (seven states,
two of them final). In short: **ABANDONED** is written only by `Gateway.abandon` under the `user` authority, in one
transaction with the authority row, the closing of the open attempt and the revocation of an unconsumed permit;
**expiry** is a flag, not a state: an open effect past its per-effect deadline is flagged once, one notice goes to
the user's queue and callback, the effect stays open and in `pending()`, and the runtime neither dispatches it on
`first` or `terminal_absence` nor grants `terminal_absence` for it. The audit checks all of this (I1, I3, I4, I5, EX).

Scripts added to the E0 trial (each on 6 worlds x 2 goals, killed at every firing of every hook; the totals are in
Section 1): the user abandons before dispatch, right after dispatch, or after the policy and scheduler have run; the
user accepts another attempt for an effect left UNRESOLVED; the effect has a deadline of 3, 12, 25 or 60 simulated
seconds; the agent tries every door (`user` authority without acceptance, a blind dispatch, `terminal_absence`
without readings, CONFIRMED without evidence, abandon without the user). After a restart the user's decision is
taken again if it was not committed.

| Script | Kill trials | With a violation | Final status of the effect | What the rule promises, counted |
|---|---:|---:|---|---|
| `abandon_after_dispatch` | 106 | 0 | ABANDONED 106 | ABANDONED in 106; of those still in `pending()`: 0; dispatched after the abandon: 0; a re-proposal under the same task dispatchable: 0; abandoned although a tap of it had applied: 36 |
| `abandon_after_policy` | 2068 | 0 | ABANDONED 964, CONFIRMED 1104 | ABANDONED in 964; of those still in `pending()`: 0; dispatched after the abandon: 0; a re-proposal under the same task dispatchable: 0; abandoned although a tap of it had applied: 0 |
| `abandon_before_dispatch` | 59 | 0 | ABANDONED 59 | ABANDONED in 59; of those still in `pending()`: 0; dispatched after the abandon: 0; a re-proposal under the same task dispatchable: 0; abandoned although a tap of it had applied: 0 |
| `agent_misuse` | 1911 | 0 | CONFIRMED 1015, UNRESOLVED 896 | trials in which any door opened: 0 |
| `deadline_12` | 1556 | 0 | CONFIRMED 629, UNRESOLVED 927 | expired in 1448; without exactly one notice: 0; notices never delivered to the callback: 0; open but not in `pending()`: 0; reissued after the deadline: 0 (before it: 0); confirmed later by observation: 521; duplicates: 0 |
| `deadline_25` | 1488 | 0 | CONFIRMED 608, UNRESOLVED 880 | expired in 1311; without exactly one notice: 0; notices never delivered to the callback: 0; open but not in `pending()`: 0; reissued after the deadline: 0 (before it: 0); confirmed later by observation: 431; duplicates: 0 |
| `deadline_3` | 1575 | 0 | CONFIRMED 654, UNRESOLVED 921 | expired in 1551; without exactly one notice: 0; notices never delivered to the callback: 0; open but not in `pending()`: 0; reissued after the deadline: 0 (before it: 0); confirmed later by observation: 630; duplicates: 0 |
| `deadline_60` | 2086 | 0 | CONFIRMED 960, UNRESOLVED 1126 | expired in 1279; without exactly one notice: 0; notices never delivered to the callback: 0; open but not in `pending()`: 0; reissued after the deadline: 0 (before it: 1401); confirmed later by observation: 153; duplicates: 255 |
| `user_reissue` | 2093 | 0 | CONFIRMED 2064, UNRESOLVED 29 | a `user` attempt in 1091; duplicates by user reissue: 0 |

- "Abandoned although a tap of it had applied" (36 trials) is not a violation: the user ended an effect whose
  outcome was unknown, and the authority row records the status it was abandoned in. It is a loss to count, like `dup`.
- A notice is delivered at least once: a kill between the expiry commit and the callback delivers it again after the
  restart. Trials in which the callback ran more often than there are notices: 0.

### Identity and the lifecycle (rule 2)

The rule (`Store.propose`): rule 1 is unchanged and covers final states (a re-proposal under the task key of an
abandoned effect resolves to it and is not dispatchable). A rule-2 candidate is an effect that is not final and is
not an expired effect whose permit was never consumed. So an abandoned effect never blocks another task's identical
proposal, and neither does an expired effect that was never sent. An expired effect that may have dispatched still
makes an identical proposal `suspected_same` (**hold**, the default): letting it through would be a reissue by
another door. The refusal says so, queues a `blocked_by_expired` notice, and ends when the user abandons the
expired effect or authorises a distinct one. `rule2_expired="release"` is the alternative, measured below.

`identity_eval.py`, seed 20261125, 100 proposals per category. Lifecycle categories (wrong / n):

| Category | Truth | Rule 1 alone | Rules 1 + 2, hold (default) | Rules 1 + 2, field-aware normaliser | Rules 1 + 2, release |
|---|---|---:|---:|---:|---:|
| `distinct_new_key_identical_after_abandoned` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 | 0 / 100 |
| `distinct_new_key_identical_after_expired` | should not merge | 0 / 100 | 100 / 100 | 100 / 100 | 0 / 100 |
| `new_key_identical_after_expired_unsent` | should not merge | 0 / 100 | 0 / 100 | 0 / 100 | 0 / 100 |
| `replan_new_key_after_abandoned` | should merge | 100 / 100 | 100 / 100 | 100 / 100 | 100 / 100 |
| `replan_new_key_after_expired` | should merge | 100 / 100 | 0 / 100 | 0 / 100 | 100 / 100 |
| `replan_same_key_after_abandoned` | should merge | 0 / 100 | 0 / 100 | 0 / 100 | 0 / 100 |
| `replan_same_key_after_expired` | should merge | 0 / 100 | 0 / 100 | 0 / 100 | 0 / 100 |

- Hold refuses every distinct identical proposal made after an expired, dispatched effect (100 of 100 wrong merges,
  all refused, none silent) and merges every replan of it (0 of 100 wrong splits). Release does the opposite: 100 of 100
  replans become a new, dispatchable effect while the original may have applied.
- **The block under hold does not end by itself.** Of 100 refused proposals, 100 were still refused after ten more
  proposals and a simulated day. The user was notified in 100 (one `blocked_by_expired` notice per refusal). Both ways
  out worked: `authorize_distinct` gave a dispatchable effect in 100, and after `abandon` the proposal was new in 100.
- After an abandon, a replan under a new task key is a new effect (100 of 100 wrong splits, in every arm): the user's
  cancellation binds the task key, not the content. This is the same gap as a replan after CONFIRMED.

The sixteen categories of `runtime/RESULTS.md` draw the same proposals and give the same counts here:

| Arm | Wrong splits (of replans) | Wrong merges (of distinct effects) | of which silent (rule 1) | of which refused (rule 2) |
|---|---:|---:|---:|---:|
| Rule 1 alone | 700 / 900 (77.8%) | 100 / 700 (14.3%) | 100 | 0 |
| Rules 1 + 2, default normaliser | 421 / 900 (46.8%) | 300 / 700 (42.9%) | 100 | 200 |
| Rules 1 + 2, field-aware normaliser | 200 / 900 (22.2%) | 300 / 700 (42.9%) | 100 | 200 |

## 5. Random-time kills at scale

A child process runs 5 rounds on one store; each round recovers everything `pending()` returns, proposes and
dispatches 6 new effects (some with deadlines), runs the policy for them, serves the obligations for 20 simulated
seconds, lets the user abandon some open effects and accept another attempt for others, and sweeps for expiry. The
child writes the name of the phase it enters and of every crash hook it passes to a marker file. It is SIGKILLed a
uniformly random time after it starts; the parent audits; the next child continues on the same store, so its first
phase recovers what the kill left. 400 chains of 4 kills over 6 worlds and 2 goals, then one run without a kill.

| Phase the kill landed in | Kills | Kills after which the audit found a violation |
|---|---:|---:|
| opening the store, first `pending()` | 30 | 0 |
| recovery of what was pending | 380 | 0 |
| propose and dispatch | 476 | 0 |
| policy run on the new effects | 573 | 0 |
| scheduler | 114 | 0 |
| user decisions and expiry sweep | 19 | 0 |
| after the last round, before exit | 7 | 0 |
| **total landed** | **1599** | **0** |

- Kills planned: 1600; not landed because the child had already finished: 1. Recovery-side phases
  (recovery, policy, scheduler, user) took 1086 of the 1599 kills, dispatch 476.
- The delay of each kill is uniform between 0 and the measured length of an uninterrupted first run in that world: `applied_reply_lost` 0.05 s, `not_applied` 0.24 s, `applies_late` 0.05 s, `pending_not_sent` 0.05 s, `applies_late_beyond_wait` 0.05 s, `not_applied_twice` 0.38 s.
  Where that is short the kills fall in the first rounds; later generations start with more to recover and run longer.
- Where a kill landed depends on wall time and is not reproducible; the plan (worlds, delays, seeds) is.
- Last crash hook passed before the kill: `between_observations` 498, `after_tap_before_observation` 195, `before_permit_commit` 135, `after_status_commit` 132, `after_permit_commit_before_tap` 131, `before_status_commit` 115, `after_advance_before_reading` 79, `after_advance_action_before_record` 63, `after_wakeup_before_check` 60, `after_expiry_commit_before_notify` 18, `after_check_before_reschedule` 12, `after_reading_before_authority` 4, `after_authority_grant_before_new_attempt` 2; none yet in the phase: 155.
- 24978 effects and 31857 taps in the stores; 8713 effects open at the moments of the kills; 3305 abandoned and 6534 expired by
  the end. Chains with a violation: 0; at most 1 tap on a permit; the final run failed in 0 chains.
- Losses by truth: duplicates 496 (by controller reissue 496, by user reissue 0), false completions 0, abandoned
  although a tap had applied 0.
- The dispatch-only workload of `runtime/` (150 effects back to back, 0.52 s): 60 trials, 56 killed, 52 part-way,
  0 with a violation.

## Dispatch-path overhead (rerun, because dispatch now also checks the deadline)

`overhead.py` unchanged: `propose` plus `dispatch` with a tap that does nothing; WAL, `synchronous=FULL`; 5 rounds of
600 effects per setting.

| `fullfsync` | Iterations | Before the tap: median | p95 | `propose` + `dispatch` total: median | p95 | `runtime/`: total median |
|---|---:|---:|---:|---:|---:|---:|
| off | 3000 | 0.398 ms | 1.484 ms | 0.448 ms | 1.691 ms | 0.288 ms |
| on | 3000 | 8.953 ms | 19.293 ms | 13.066 ms | 26.981 ms | 12.118 ms |

The machine was shared and loaded during both measurements (1-minute load average at the start of the rounds here:
10.6, 9.7, 9.0, 9.5, 10.3), so the difference between the two columns is not a clean measurement of the added check.

## What this shows

- The store, gateway, policy interpreter and scheduler held I1 to I5, the state machine and the expiry rules under
  process death at every enumerated firing of 14 hooks, under a second death during recovery, under the lifecycle
  scripts, and under SIGKILL at hooks and at random times: 26177 kill trials, 0 with a violation, at most 1 tap on any
  permit, against a simulated world.
- The audit behind that sentence flags 9075 of 9133 mutant trials that executed a mutated path, on 20 mutants covering
  each of I1 to I5 at least twice and the lifecycle rules, and flags none of 1376 trials of the unmutated runtime on
  the same grid.
- With `synchronous=FULL` the store came back from 44 abrupt guest cuts with every acknowledged commit and with a
  committed permit behind every tap in the host journal (73032 taps, 235349 acknowledged commits); the same test loses
  commits with `OFF` and `NORMAL`. The 1 audit message(s) in those cuts were the audit's own error (Section 3).

## What this does not show

- **Establishment by proof.** Every statement above is a count over enumerated or sampled executions. Firings are
  enumerated exhaustively only for one effect per trial, one kill or two, the policies and worlds listed; second
  kills under a lifecycle script are a sample (10000 of 63755 pairs); three or more kills, concurrent writers and several
  effects interleaved are exercised only by the random-time workload.
- **That the audit catches every fault.** It missed 58 of 9133 executed mutant trials (Section 2), it sees ordering
  faults only with tap times on a shared clock or a kill in the window, and it is a check of the state at restart:
  a violation that a later transition repairs between two audits can leave no trace. The mutants are 20 faults we
  thought of; flagged / executed on them is not a detection probability for faults we did not think of.
- **Host power loss.** Section 3 cuts a guest. The host kept power; nothing here exercises the host's `fsync`,
  `F_FULLFSYNC` or a drive cache, and the hypervisor's disk cache mode was not varied.
- **Anything about a real app or a device.** The simulated app's views, lags, pending operation and idempotent
  resend are invented; no Android device was involved; the device dispatch path (an adb tap between the permit
  commit and the next observation) is not run here. The new hooks and `audit(...)` are built for it.
- **That a real agent cannot bypass the gateway**, that duplicates are prevented when absence is concluded wrongly
  (`applies_late_beyond_wait`), or that identity is solved (Section 4 and `runtime/RESULTS.md`).
- **That the user's decisions are right.** `ABANDONED` and the `user` authority record a decision; 36 abandoned
  effects had in fact applied in the world.
- **A deadline in wall time on a device.** Deadlines are store-clock times; trials use the simulated clock. An effect
  is flagged by the first sweep at or after its deadline, and sweeps happen only when the runtime runs. The store
  clock is the wall clock unless a harness injects another: a clock stepped backwards delays an expiry, one stepped
  forwards brings it on early (Section 3 met a backward step).

## Design decisions and deviations in this version

1. `STATES` and `EFFECT_TRANSITIONS` keep the six-state machine of `reframe.md` Section 3.2 verbatim; the extended
   machine is `ALL_STATES` and `TRANSITIONS`. `HOOKS` keeps the six gateway hooks; `NEW_HOOKS` and `ALL_HOOKS` are new.
2. **Rule 2 under expiry is "hold", not automatic release.** The request was that an expired effect must not block
   an identical proposal forever. As built: an abandoned effect and an expired effect that was never sent do not
   block; an expired effect that may have dispatched blocks until the user decides, with a notice per refusal. A
   timed release would dispatch a possible duplicate on the runtime's own authority. `rule2_expired="release"`
   exists and is measured (Section 4).
3. Past its deadline an effect is not dispatched even on its first, never-consumed permit; only an attempt that the
   `user` authority created after the expiry can be. An expired, never-sent effect can only be abandoned or left.
4. `advance` actions (the app's own resend under `native_resume`) are still allowed after expiry: the runtime issues
   no request of its own there. Observation continues, and an expired effect can still become CONFIRMED.
5. The deadline is fixed at preparation (same trigger as the goal scope); there is no extension call.
6. I4 was widened, and this is a change of wording: it now reads "a final state is backed by what is on record"
   (CONFIRMED by a positive reading for the recorded goal, ABANDONED by a `user` authority), see `API.md`.
7. The store schema is version 2. A store of `runtime/` is refused unless opened with `migrate=True`; after that the
   v1 runtime refuses it. Nothing in the running device campaigns is touched.
8. The two wrong gateways of `runtime/e0_lib.py` are kept for its tests; Section 2 replaces them as evidence.
9. Scheduler checks read the number of `advance` actions already taken from the records, so a kill between an
   `advance` action and its record lets a check run it once more than `max_advances`. In the simulated app that
   resend is idempotent (one server instance, tested); for a real app it is the adapter's contract that must say so.

## 6. Identity rule 2c: an identical proposal shortly after a confirmation (added 26 November 2026)

Written by `rule2c_results.py` (called from `make_results.py`) from `results/e0_rule2c.json`, `results/identity_rule2c.json`,
`results/tests_rule2c.json` and `results/rule2c_reruns.json`. Definition and API: `API.md`, "Identity rule 2c".

Why: on the device, a restarted LLM agent under a new task key repeated a send that the recovery had already confirmed
(`agent/AGENT.md`, result 3). Rule 2 links a proposal only to effects that are not final, so it could not act.

The option is off by default. With `Gateway(rule2_confirmed_window_s=W)` a proposal under another task key whose app,
account, operation and normalised arguments equal those of an effect that was dispatched and became `CONFIRMED` at most
W seconds ago (store clock, time of the commit of the transition) is `suspected_same`: no permit, the existing handle is
returned, `Proposal.blocker_confirmed_recently` holds the age, and only `authorize_distinct` (the `user` authority) makes
it an effect of its own. Nothing is written except the proposal row; no new state, transition or table.

### With the option off, earlier results are unchanged

- Unit tests: 184 run, all pass (166 recorded before in `tests.json`, 18 new in `tests/test_rule2_confirmed_window.py`); the earlier test files give the same counts and pass: yes. `tests.json` itself was not regenerated, so its keys keep their values.
- `identity_eval.py` rerun with the new code: `results/identity.json` regenerated byte for byte: yes.
- Mutant audit rerun with the new code (`results/mutants_rerun_with_rule2c_code.json`): 20 mutants compared with `mutants.json` on trials, executed, flagged, missed and aborted, plus the totals (executed 9133, flagged 9075, missed 58) and the unmutated control (1376 trials, 0 flagged): identical.
- Full E0 enumeration rerun with the new code and the recorded arguments (`results/e0_rerun_with_rule2c_code.json`): 26148 kill trials (23466 at hooks in process, 1056 at hooks by SIGKILL, 1626 random-time SIGKILLs landed), 0 with a violation, at most 1 tap on a permit; 144 no-kill controls, 0 with a violation. Recorded in `e0.json`: 26181 kill trials (23466, 1056, 1659), 0 with a violation; 144 controls. The at-hook trial counts, the violations per invariant, the taps per permit and the controls are identical; the number of random-time kills that land depends on timing and is not compared.
- A first rerun was started by mistake with the script's default arguments (fewer sampled double kills and chains): 21707 kill trials, 0 with a violation (`results/e0_rerun_default_args_with_rule2c_code.json`).

### Crash points on the new path (`e0_rule2c.py`, simulated app)

Workload: propose, dispatch and confirm; an identical proposal under a second key (refused by rule 2c); the caller
dispatches the returned handle anyway (refused); variant `user_separates`: `authorize_distinct`, dispatch, confirm, and a
third identical proposal under a third key (refused again). After a kill the same workload runs again on the reopened
store. Kill points: every firing of every crash hook during the workload, and five harness points where no hook fires
(before and after the refused proposal, after the refused dispatch, after the separation, after the third proposal);
each once as an in-process crash and once as a real SIGKILL of a child process. Window 600 s.

| | Trials | Kill reached | Trials with an invariant violation | Max taps on one permit | Refused handle dispatched | Third proposal made an effect | More instances than wanted |
|---|---:|---:|---:|---:|---:|---:|---:|
| All kills | 452 | 452 | 0 | 1 | 0 | 0 | 0 |
| in-process | 226 | 226 | 0 | 1 | 0 | 0 | 0 |
| SIGKILL | 226 | 226 | 0 | 1 | 0 | 0 | 0 |
| around the refusal (3 harness points) | 36 | 36 | 0 | 1 | 0 | 0 | 0 |
| around the user separation | 64 | 64 | 0 | 1 | 0 | 0 | 0 |
| no kill (controls) | 6 | 6 | 0 | 1 | 0 | 0 | 0 |

Violations by check, all kills: I1 0, I2 0, I3 0, I4 0, I5 0, SM 0, EX 0. Hooks that never fire on this path (scheduler and expiry): `after_wakeup_before_check`, `after_check_before_reschedule`, `after_expiry_commit_before_notify`.

Against the world's truth (losses, not invariants). "Wanted" is one instance when the proposal stays refused and two
when the user separates the pair.

| World | Variant | Kill trials | Fewer instances than wanted | of which every effect is `CONFIRMED` | of which the first effect was left open |
|---|---|---:|---:|---:|---:|
| clean | refuse_only | 46 | 0 | 0 | 0 |
| clean | user_separates | 66 | 2 | 2 | 0 |
| applied_reply_lost | refuse_only | 46 | 0 | 0 | 0 |
| applied_reply_lost | user_separates | 66 | 2 | 2 | 0 |
| not_applied | refuse_only | 104 | 2 | 0 | 2 |
| not_applied | user_separates | 124 | 124 | 122 | 2 |

**Finding against the design.** After the user separates two identical effects, the second one can be reported
`CONFIRMED` without an instance of its own: the policy's reading asks whether the content is present, and the first copy
answers. This happened in 126 of 256 kill trials of `user_separates` (all of world `not_applied`, where the second effect's
first tap is not applied, the no-kill control included, and the kills between the second effect's permit commit and its tap
in the other worlds). It is the limit already recorded for rule-2 splits (two identical wanted effects are confused
after a split); rule 2c makes such splits more frequent, because every wanted repeat inside the window needs one.

### Identity errors with the option off and on (`identity_eval.py --rule2c`)

100 synthetic proposals per category, a separate random stream; the base effect is dispatched and confirmed, then the
second proposal arrives at a random age inside the window (0 to 600 s) or after it (up to ten windows). Default normaliser.

| Category | Truth | n | Off: new / refused / same effect | Off: wrong | On: new / refused / same effect | On: wrong | On: refusals that name rule 2c | On: left by the user authority |
|---|---|---:|---|---:|---|---:|---:|---:|
| `a_replan_new_key_identical_inside_window` | replan | 100 | 100 / 0 / 0 | 100 | 0 / 100 / 0 | 0 | 100 | 100 |
| `a_replan_new_key_paraphrased_inside_window` | replan | 100 | 100 / 0 / 0 | 100 | 100 / 0 / 0 | 100 | 0 | 0 |
| `a_replan_new_key_reformatted_inside_window` | replan | 100 | 100 / 0 / 0 | 100 | 9 / 91 / 0 | 9 | 91 | 91 |
| `b_replan_new_key_identical_after_window` | replan | 100 | 100 / 0 / 0 | 100 | 100 / 0 / 0 | 100 | 0 | 0 |
| `b_replan_same_key_identical_after_window` | replan | 100 | 0 / 0 / 100 | 0 | 0 / 0 / 100 | 0 | 0 | 0 |
| `c_distinct_wanted_repeat_identical_after_window` | distinct | 100 | 100 / 0 / 0 | 0 | 100 / 0 / 0 | 0 | 0 | 0 |
| `c_distinct_wanted_repeat_identical_inside_window` | distinct | 100 | 100 / 0 / 0 | 0 | 0 / 100 / 0 | 100 | 100 | 100 |
| `c_distinct_wanted_repeat_reformatted_inside_window` | distinct | 100 | 100 / 0 / 0 | 0 | 0 / 100 / 0 | 100 | 100 | 100 |
| `d_distinct_one_token_inside_window` | distinct | 100 | 100 / 0 / 0 | 0 | 100 / 0 / 0 | 0 | 0 | 0 |
| `d_distinct_other_recipient_inside_window` | distinct | 100 | 100 / 0 / 0 | 0 | 100 / 0 / 0 | 0 | 0 | 0 |

Totals: wrong splits 400 of 500 (off) and 209 of 500 (on); wrong merges 0 of 500 (off) and 200 of 500 (on), of the latter 200 refused visibly and 0 silent.

- (a) A replan under a new key inside the window is caught when its normalised arguments are equal: 109 of 300 wrong splits remain, all from rewordings the default normaliser does not equate (paraphrases, and punctuation edits such as a hyphen for a space).
- (b) After the window the rule does nothing: a replan under a new key is a new effect again (100 of 100 under a new key; a replan under the same key is still rule 1).
- (c) **The cost.** A distinct, wanted repeat inside the window is refused by construction: 200 of 200 (0 with the option off). Every one of these refusals is visible (`suspected_same`, not dispatchable, reason `suspected_same_effect_confirmed_recently`, 200 of 200) and none is silent; the user authority ended 200 of 200. After the window the repeat goes through (0 of 100 wrong).
- (d) Distinct effects with different arguments are not touched: 0 of 200 wrong.
- On the 23 categories of `identity.json` (second proposal right after the confirmation), turning the option on changes 2 categories (`distinct_new_key_identical_after_confirmed`, `replan_new_key_after_confirmed`): wrong splits 521 to 421, wrong merges 400 to 500. The rule moves errors from silent duplicates to visible refusals; it does not remove them.

### What this does not show

- The window is a guess about how soon a replan follows a confirmation; nothing here measures real agents' delays or how often
  users want an identical repeat within ten minutes. Both error counts above are by construction of the generator.
- A replan that arrives after the window, or with reworded arguments, is still a duplicate.
- The refusal needs someone to answer it. No user was in any of these runs; `authorize_distinct` was called by the test harness.
- Simulated app only in this section; the device measurement is `agent/AGENT-fresh2.md`.
