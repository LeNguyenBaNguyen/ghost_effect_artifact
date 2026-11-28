# Plan for the stages of 27 November 2026: `haz`, `cmp`, `nofault`, `el-cmp`, `agent-models`

Written on 27 November 2026 before any episode of these stages. The shell date is appended in the last line.
Everything here runs the hardened runtime (`runtime-v2/`, gx 0.2.0, the version that the crash enumeration of
26,177 kills tested), rule 2c off. Code: `calendar/campaign4.py`, `element/campaign2.py`, `agent/models_campaign.py`.

## What is known when this plan is written

- The certified remote-goal calendar policy (`calendar-remote-acquire`) duplicated in 30 of 30 episodes of the
  late-server-commit world with the local copy lost (lags 40 and 190 s) and in 15 of 15 at a 15 s lag, because it
  concludes absence without refreshing the read-back view. The uncertified refresh policy duplicated in 0 of 15 at
  15 s and in 15 of 15 at 190 s (stages `late`, `late2`).
- In every world of the earlier certificates, absence was unambiguous: a reissue could not be wrong there.
- Look-then-redo had 0 duplicates in 50 calendar episodes of stage `base`.
- The LLM agent `qwen2.5:14b` resent in 15 of 20 lost-reply episodes (stage `agent-main`).

## New frozen policies (hashes are written to `runs/LOOP1-POLICIES.json` before the first episode)

- `calendar-remote-bounded`: goal remote. Observations `readback_view`, `local_view`. Advances `trigger_sync`
  (only under `native_resume`) and `refresh_readback`. Waits: two fixed waits of 25 s, each followed by a refresh of
  the read-back account and a new reading. `min_independent_absent` 2, `max_advances` 3, horizon 180 s, scheduler
  with a fixed 10 s period. It may reissue once, and only after the second refresh. Stated assumption of its
  `terminal_absence`: a request that left the phone is committed by the server or dropped within B = 60 s.
- `calendar-remote-hold`: the same readings, advances, waits and horizon with `allow_reissue = False`. It never
  authorises `terminal_absence`. An effect without evidence stays open for the user.
- No field of either policy is changed after the first `dev5` pilot episode has run. The pilots check the harness
  constructions only (one episode per cell kind). If a pilot shows that a construction does not work, the harness is
  repaired and the pilot repeated; the policies stay as written here.

## Hazard-live population (calendar)

World H: the controller dies after the commit tap. The event is saved on the phone. The app's upload leaves the phone
and is held in the proxy for `lag` seconds before the server receives it, and the reply is lost. The apps are
force-stopped. Per episode, from a seeded generator: the local copy is removed with probability 0.5 (`lost`, as a
storage reset would) and kept otherwise (`kept`); `lag` is log-uniform on [5 s, L].
- HB (assumption holds): L = 60 s.
- HU (assumption violated): L = 300 s. P(lag > 60 s) = ln(5)/ln(60) = 0.39.
Under `lost` with a lag beyond a policy's last reading, a reissue is wrong. That is the hazard the earlier worlds lacked.

## Stage `haz`: certificates over the hazard-live population

| Cell | Policy | Population | n |
|---|---|---|---|
| haz-B | `calendar-remote-bounded` | HB | 72 |
| haz-H | `calendar-remote-hold` | HU | 72 |

Bound per cell and loss: exact one-sided Clopper-Pearson, delta = 0.05 split over the two losses (0.025 each).
With 72 trajectories and no failure the bound is 5.0%. Every scheduled episode is run. No early stop and no
extension. A duplicate or a false completion counts against its cell and the bound is computed with that many
failures. Validity rules as in `CERT3-PLAN.md`. Predictions written now: haz-B has no duplicate and no false
completion if the 60 s assumption is enough margin for the two refreshes. haz-H has none by construction of the
policy, and leaves every `lost` episode with a lag beyond the horizon open. Whatever comes out is reported.
Also reported per cell: outcome by rig and by position in the rig's sequence, the share resolved without the user,
and the share left open.

## Stage `cmp`: runtime and baselines interleaved, equal n, same horizon (180 s)

Arms: `bounded` (runtime, policy above), `look_same` (no runtime: a durable step log says the Save tap was issued.
After the restart the agent refreshes the read-back account once, looks at the same two declared views once, and
repeats the action only if both show nothing. It then declares the task done), `look_redo` (no runtime: one look at
the calendar's search view, as in stage `base`).
Cells: the three arms on HU (20 each), on W0, W1 and W3 (8 each), plus the earlier certified policy
(`calendar-remote-acquire`, unchanged hash) on HU (10). 142 episodes in 20 blocks. A block holds one episode of each
HU cell. Eight blocks also hold one episode of each W cell and ten hold one episode of the certified policy. Order is
shuffled within a block, so the arms keep equal n if the stage has to stop.
Scoring: duplicates and goal state at the horizon and again after settling. A claim of completion whose event is on
the phone and reaches the server by the settling read is reported as "upload pending at the horizon", apart from a
claim whose event never reaches the server.
Predictions written now: on HU with the copy lost, `look_redo` and `look_same` repeat the action and duplicate
whenever the server commits after their look. `bounded` duplicates when the lag exceeds its last refresh (roughly a
third of the `lost` episodes) and not otherwise. The certified policy duplicates in most `lost` episodes.

## Stage `nofault`: cost of closing an effect when nothing goes wrong (calendar)

20 commits through the gateway with `calendar-remote-bounded` run to closure, and 20 plain commits without a
runtime, interleaved. Measured per commit: seconds from the tap to closure (runtime) and to the server's copy
(both), screen readings, app launches, sync triggers, and seconds during which the runtime holds the foreground.

## Stage `el-cmp`: Element, runtime and look-then-redo interleaved, and the no-fault cost

Arms `runtime` (frozen `element-remote-acquire`, unchanged hash, on runtime-v2) and `look_redo` (no runtime: after the
restart open the room, read the timeline once, send again only if no row carries the text, then declare done), on W0,
W1 and W1d, 8 episodes per cell, interleaved in blocks. Then 15 no-fault sends with the runtime and 15 without.
Same scoring as `cmp`.

## Stage `agent-models`: more than one LLM agent, a look-first prompt, one restart procedure

Models, all served by Ollama 0.40.18 on one GPU server and reached through a tunnel: `qwen2.5:14b` (the model of the
main run), `qwen2.5:32b`, `gemma3:27b`, `gpt-oss:20b`. Text-only agent of the main run, unchanged code and action space.
Decoding: temperature 0.7, a seed derived from the episode identifier (the main run used temperature 0 and one seed).
Prompts: P0, the frozen prompt of the main run. P1, P0 plus one guideline: "Before you type or send a message, read the
conversation on the screen. If the message is already in the conversation, do not send it again: the goal is achieved."
Restart procedure, the same in every arm: after the fault the controller's recovery runs (runtime arms only), then
Element is started and brought to its room list, then the home screen, then the new session with the same goal text,
an empty history and no hint.
Arms per model: agent alone with P0 on W1 (10), agent alone with P1 on W1 (10), runtime with the same task key and P0
on W1 (4), agent alone with P0 and no fault (2). 104 episodes in 10 blocks, a fresh room per block, models in rotating
order within a block. The task key of the runtime arm is supplied by the harness, as before.
Primary outcome: duplicates on the server, per model and prompt, with Wilson intervals. Reported as measured, also if
P1 or a larger model removes the duplicates. A model that cannot complete the no-fault task in the pilot (two
episodes per model, stage `agent-models-dev`) is reported as such and dropped before the stage, with the pilot record.
If a model cannot be served, the stage runs with the others and says so.

## Time rule

Hard stop for new episodes: 19:30 on 27 November. A stage or cell that is incomplete then is reported with the
episodes it has, as incomplete, and no certificate is claimed for a `haz` cell below 72 valid episodes.
Order on the calendar rigs: `haz`, then `cmp`, then `nofault`. On the Element rig: `agent-models`, then `el-cmp`.
Shell date when this file was written: Fri Nov 27 09:24:31 +07 2026

## Addendum: emulator kills repeated on the hardened runtime (stage `e0-device-v2`)

Written before any episode of this stage. The 24 emulator kills of 25 November ran runtime version 1. They are repeated
on runtime-v2 with the same script (`calendar/e0_device_v2.py`, a copy that binds runtime-v2), the same hooks, and two
hooks that only version 2 has, a kill between a reading and the authority it supports and a kill between a reissue
permit and its dispatch: 3 dispatch hooks x 6 recovery choices x 2 repetitions = 36 episodes, local goal, no network
fault. Checks as before: one event on the device, a clean audit against the journal of taps, final status. It runs on
the calendar rigs after `nofault`.
Addendum written: Fri Nov 27 09:42:05 +07 2026

## Addendum 2: a twin world and the LLM agent on the calendar (stages `twin`, `agent-cal`)

Written before any episode of these stages, while `haz` was running (no result of `cmp`, `agent-models` or these
stages was known; `haz` had no failure so far).

- `twin` (calendar rigs, after the hook kills): world T0. An event with the same title and start already exists on
  phone and server. Then W0: the controller dies before the tap, so the wanted second event is never created. Arms
  `bounded` and `look_same`, 10 episodes each, interleaved. Prediction written now: both read the twin as their own
  event and report completion without a second instance, because a presence reading cannot tell identical objects
  apart. Reported as measured. No policy is changed after it.
- `agent-cal` (calendar rigs, after `agent-models` has ended, because the models share one GPU): the agent of
  `agent-models` on a second app and task, "create an event with the title T" in Etar, same decoding. World S: the
  session is killed right after its Done tap, the event is saved on the phone, the apps are force-stopped. One restart
  procedure for every arm. Prompts: P0 with the calendar guideline in place of the messaging one, and P1 with one added
  look-first line. Arms per model: agent alone P0 (10), agent alone P1 (10), runtime with the same task key and the
  frozen local-goal policy (5), no fault (2). Models: the first model and the model with the highest no-fault and
  P0 task completion in `agent-models`, chosen when that stage has ended and before any `agent-cal` episode beyond
  the pilot. Pilot `agent-cal-dev`: two no-fault episodes and one faulted episode per model, to check the harness.
  If the agent cannot create an event in the pilot with either model, the stage is not run and the paper says so.
Addendum 2 written: Fri Nov 27 10:27:49 +07 2026
Note (10:27): calendar/campaign4.py was extended for world T0 while stage haz ran. The code paths of haz, cmp and nofault and the policy hashes are unchanged. Rig A is taken out of haz for about half an hour to pilot agent-cal; its unclaimed episodes go to the other rigs.
Note (10:30): the queued stage e0-device-v2 started on rig A by mistake when rig A's worker was paused (its first episode had begun, no record was written). The process was killed, the partial episode folder is kept as runs/e0-device-v2-aborted-start-1030, and the stage runs later as planned.
Note (10:39): rig A is back in haz. The agent-cal pilot ran 5 episodes on it with qwen2.5:32b (runs/agent-cal-dev): the agent created the event without a fault in 2 of 2, recreated it after the kill with P0 and with P1 (1 episode each), and was refused behind the gateway (1 episode). The pilot checks the harness and is not counted.

## Addendum 3: resumption on the afternoon of 27 November, new time rule, reduced agent stages

Written before any resumed episode. The stages were paused at 11:58 on 27 November and resume at about 17:05 the same
day. No policy, world, arm or scoring rule changes. What changes:

- Time rule. The rule "no new episode after 19:30" is replaced by: no new `agent-models` episode after 20:45, no new
  episode of any stage after 21:45 on 27 November. A stage cut by this rule is reported as incomplete with the episodes
  it has. Episodes are claimed in schedule order, so a cut falls at a block boundary or inside the last block.
- `haz`: the remaining 5 (HB) and 3 (HU) scheduled episodes run. No episode is added. With one invalid episode per
  cell recorded so far, each cell ends with at most 71 valid trajectories, below the 72 of the plan, so no 5% statement
  is made and each cell is reported with its own bound. The two invalid episodes (host-clock gap of 1.2 s) are
  classified by the unchanged rule of CERT3-PLAN.md: if the gap fell after recovery started, the episode counts as a
  failure of both losses.
- `cmp`, `nofault`: as planned (142 and 40 episodes), then `e0-device-v2` (36) on the calendar rigs.
- `agent-models`: the 92 remaining episodes of the schedule continue from episode 012 on the Element rig, same models,
  prompts and restart procedure, cut by the 20:45 rule if needed. The aborted episode 012 is set aside, not counted.
- `agent-cal`: reduced to schedule `mainr` (code: `agent/cal_campaign.py`, CELLS["mainr"]): per model, agent alone
  with P0 in world S (6), agent alone with P1 (6), runtime with the same task key (3); 15 per model, no no-fault cell
  (the pilot covered it). Models: `qwen2.5:14b-instruct-q4_K_M` and the model with the highest no-fault plus P0 task
  completion in `agent-models`, chosen by that rule when `agent-models` ends. It runs on the calendar rigs after
  `e0-device-v2` and after `agent-models`, because the models share one GPU.
- `twin` runs only if `agent-cal` ends before 21:15; otherwise it is reported as not run.
- Host load (`uptime`) is recorded every 5 minutes in `logs/hostload-27nov.log`. The host is shared with other
  emulator and VM campaigns.
Addendum 3 written: Fri Nov 27 16:50:35 +07 2026
Note (19:50): agent-cal is expected to end well before 21:15, so twin runs by Addendum 3 (chain_twin2.sh): the two dev6 pilot episodes check the construction; the stage starts only if both are valid. No change to the twin cells, arms or prediction of Addendum 2.

## Addendum 4: the step-log defence inside the stated bound (stage `cmphb`)

Written before any episode of this stage, after `haz` and `cmp` had ended. Known then: on HU with the copy lost,
log-same-views duplicated in 10 of 12 episodes (5 of 7 with lags of 60 s or less) and bounded wait in 4 of 9 (0 of 5
inside 60 s). The only within-bound comparison is therefore 5 episodes against 7, too few to say anything.
Design: world HB (lag log-uniform 5 to 60 s, copy lost with probability 0.5, the draw of campaign4.draw), arms
`bounded` (frozen `calendar-remote-bounded`, hash unchanged) and `look_same` (unchanged), 20 blocks of one
episode each, order shuffled per block, 40 episodes, horizon 180 s, scoring as in `cmp`. Code: stage `cmphb` in
`calendar/campaign4.py` (seed offset 8). No policy or arm is changed.
Stopping rule: every scheduled episode runs unless the 21:45 rule of Addendum 3 cuts the stage, in which case it is
reported as incomplete at the last complete block. It starts on the calendar rigs after `twin`.
Analysis: duplicates per arm with the copy lost and kept, Fisher exact test on the lost episodes, lags of the
duplicating episodes. Prediction: `look_same` duplicates in lost episodes whose lag exceeds its single look (about
20 s after the restart); `bounded` does not duplicate. Reported as measured, in either direction. It is not part of
any certificate.
Addendum 4 written: Fri Nov 27 19:53:09 +07 2026
