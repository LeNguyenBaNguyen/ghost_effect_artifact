# Plan for stages `cert3`, `element-cert3`, `late` and `userpath`

Written on 26 November 2026 at about 20:20 (+07), before any episode of these stages was run. `date` at the time of
writing is recorded in the last line of this file by the shell.

## What is already known when this plan is written

Stages `cert2` and `element-cert2` have ended: 574 calendar and 153 Element episodes, all valid, no duplicate and
no false completion. Per-world bounds 9.9% (remote goal, 7 worlds, n = 54), 9.8% (local goal, 4 worlds, n = 49) and
9.0% (Element, 3 worlds, n = 51). The decision to extend was taken after seeing these results.

## Extension of the per-world certification (target: each bound at most 5%)

Same frozen policies (hashes in `runs/FROZEN-POLICIES.json`), same harness code (`calendar/campaign2.py: episode`,
`element/campaign.py: episode`), same runtime (`runtime/`, version 1), same constructions and validity rules, new
seeds and new nonces. The bound of a world is the exact one-sided Clopper-Pearson bound with delta = 0.05 split
evenly over (number of worlds x 2 losses) for that policy, as in `cert2`.

| Policy | Worlds | n so far | scheduled now | pooled n if all valid | bound at pooled n | minimum pooled n for 5% |
|---|---|---|---|---|---|---|
| calendar remote (`active_event`) | W0 to W6 | 54 | 58 | 112 | 4.91% | 110 |
| calendar local (`local`) | W0, W1, W2, W5 | 49 | 52 | 101 | 4.90% | 99 |
| Element (`runtime`) | W0, W1, W1d | 51 | 45 | 96 | 4.86% | 94 |

Stopping rule: every scheduled episode is run. There is no early stop on a failure and no extension beyond this
schedule. A duplicate or a false completion in any episode of either stage counts against its world, and the bound
of that world is then computed with that many failures. An episode that becomes invalid after recovery has started
counts as a failure of both losses (as before). An episode invalid before recovery (construction not as specified,
host sleep above 1 s) is listed and not counted, by the unchanged rules of `analyze2.py` and `cert2_analyze.py`.
If invalid episodes leave a world below the minimum pooled n, its bound is reported as it is and no episode is added.

Reported for every world: the bound of the first stage alone, of the extension alone and of the two pooled, with the
statement that the extension was decided after a first stage without a failure. The pooled zero-failure bound stays
valid under that decision: the 5% claim is made only if all pooled trajectories of a world are free of failure, and
the probability of that event is at most (1 - p)^n for any true rate p.

## Late-commit worlds on the device (stage `late`), outside the certified family

These worlds are NOT part of the certified population. They are measured separately, with the frozen policies
unchanged, and every outcome is reported, a duplicate included.

- W7, late tap. The controller dies after the permit commit while the commit tap is in flight. The tap lands on the
  phone `lag` seconds after the death (a detached `input tap` at the DONE coordinates). The apps are not stopped.
  The controller returns 5 s after its death. Lags 2, 12, 25 and 60 s. Policies: local and remote goal.
- W8, late server commit. The controller dies after the tap, the event is saved on the phone, the app's upload leaves
  the phone and is held in the network (proxy) for `lag` seconds before the server receives it; the reply is lost.
  The apps are force-stopped. Two variants: the phone keeps its local copy (`kept`), or loses it (`lost`: the row is
  removed from the calendar provider, as a storage reset would). Lags 40 and 190 s after the tap (inside and beyond
  the 120 s horizon). Policy: remote goal.
- 15 episodes per cell: 8 cells of W7 (120 episodes) and 4 cells of W8 (60 episodes). One `dev3` episode per cell
  checks the constructions first. No policy is changed after any of these results. Anything added afterwards is
  labelled as designed after the result.

## User path (stage `userpath`)

Runtime version 2 (`runtime-v2/`) with deadlines, expiry notices and abandon, on a calendar rig. The expiry notice is
posted as an Android notification. Decisions are taken by a script (no participant). Measured: number of notices per
expired effect across controller kills, whether the expired effect stays open and blocks an identical proposal, taps
after an abandon, taps after a `user` retry, and the time from deadline to notice. Plan: 10 episodes per decision
(abandon, retry, keep).
Shell date when this file was written: Thu Nov 26 20:19:21 +07 2026

## Addendum: stage `late2`, a follow-up labelled as designed after a result

Written after one `dev3` construction pilot of W8 with the copy lost (lag 40 s) ended with a duplicate, and before any
episode of stage `late` or `late2`. In that pilot the certified remote-goal policy read both views absent twice within
about 15 s and reissued without first refreshing the read-back view. That raises a question the declared stage cannot
answer: is the loss caused by the lag, or by the stale read-back view? Stage `late2` separates the two. It is a
follow-up chosen after seeing that pilot, and the paper must label it so.

- World: W8 with the copy lost, as in `late`.
- Cells, 15 episodes each: (a) the certified policy (`active_event`) with a lag of 15 s, so that the server has
  committed before the policy's second reading; (b) the refresh policy of the acquisition stage (`refresh`,
  `calendar-remote-refresh`, defined in `campaign2.py` on 25 November and unchanged), lag 15 s; (c) the refresh policy,
  lag 190 s.
- Expectation written now: (a) duplicates, because the read-back view is stale whatever the lag; (b) does not
  duplicate if the refresh shows the committed event; (c) duplicates, because the commit comes after every wait.
- The refresh policy is not certified and no certificate is claimed for it. No policy is changed after these results.
Addendum written: Thu Nov 26 20:36:36 +07 2026

## Addendum 2: carry-over found during stage `late`

See `runs/late/CARRYOVER.md`. A late tap changed the calendar app's default calendar on one rig, and six later
episodes ran in that state. They are reported as their own group and replaced in their cells by new episodes. A fixture
check of the default calendar now precedes every episode of every stage and its value is recorded before and after.
Addendum 2 written: Thu Nov 26 21:58:02 +07 2026
