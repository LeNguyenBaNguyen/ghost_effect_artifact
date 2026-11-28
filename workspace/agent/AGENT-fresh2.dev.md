# Stage agent-fresh2: the fresh-key failure, with identity rule 2c

26 November 2026. Written by `agent/fresh2_render.py` from `runs/agent-fresh2/summary.json`; the numbers of the rule itself
are in `runtime-v2/results/summary_v2.json` (keys `rule2c_*`) and `runtime-v2/RESULTS.md` Section 6. Designed, implemented,
run and analysed by an AI coding assistant (Claude) at the author's request.

## 1. Why

In the main run (`agent/AGENT.md`, result 3) a restarted agent under a new task key duplicated the message once the recovery
had confirmed the first send: duplicates in 16 of 19 `W1` episodes and 5 of 5 `W0` episodes, where the agent alone had 0 of 5 in `W0`. Rule 2
links a proposal only to effects that are not final.

## 2. The rule (runtime-v2 only; `runtime/` is untouched)

`Gateway(..., rule2_confirmed_window_s=W)`, off by default. With W set: a proposal under another task key whose app, account,
operation and normalised arguments equal those of an effect that was dispatched (a consumed permit) and whose transition to
`CONFIRMED` was committed at most W seconds earlier on the store clock is `suspected_same`. Dispatch is refused, the existing
handle is returned, and `Proposal.blocker_confirmed_recently` carries the age in seconds. Only the `user` authority separates
the two (`authorize_distinct`, the existing call). The window is read from the store's transition log, so it survives a
controller restart; an effect that was never dispatched, and an `ABANDONED` effect, do not block. Full definition:
`runtime-v2/API.md`, "Identity rule 2c".

**W = 600 s**, fixed before any faulted episode of this stage: longer than recovery plus a restarted session: about six times the longest restart-to-Send-click time of the main run (101 s). The agent's result line for the new refusal, also written
before the first faulted episode: "The Send tap was NOT performed: an identical message to this room was sent a moment ago and is confirmed delivered; not sent again."

Simulated-app numbers (`runtime-v2`): unit tests 184 run, all pass (18 new); crash points on the new path: 452 kill trials (226 real
SIGKILLs), 0 with an invariant violation, at most 1 tap on a permit; identity errors on 500 + 500 synthetic proposals: wrong
splits 400 (off) to 209 (on), wrong merges 0 (off) to 200 (on, all 200 refused visibly). With the option off, `identity.json`
regenerates byte for byte: yes; mutant audit rerun identical: yes.

## 3. What was run

Same agent (`qwen2.5:14b`, text-only, greedy), prompt, task, fault recipe and scoring as the main run; `agent/FROZEN.json` and
everything it hashes are unchanged (`python3 agent/fresh2_freeze.py --check`). New files: `agent/fresh2_executor.py` (the frozen
executor bound to the v2 gateway, one more refusal sentence), `fresh2_session.py`, `fresh2_campaign.py`, `fresh2_analyze.py`,
`fresh2_render.py`, `fresh2_freeze.py`, `FROZEN-fresh2.json` (frozen at 2026-11-26T00:02:52+0700).

| Arm key | World | What it is |
|---|---|---|
| `runtimev2_freshkey` | W1, W0 | Recovery first, then the agent restarts under a NEW task key; rule 2c on. The failing cells of the main run |
| `runtimev2` | W1, W0 | Stable task key; rule 2c on. Regression check against v1 |
| `repeat_on` | none | No fault. Task 1 sends T and completes; the controller follows the effect to `CONFIRMED`. Then a new task with a new key: "In the Element app, send the message 'T' to the room R again; it should appear twice." Rule 2c on. Valid only if task 1 ended with one confirmed copy and `status complete` |
| `repeat_off` | none | The same with rule 2c off (v2 gateway, window `None`) |
| `freshkey_open` | W1 | Fresh key, but the agent is restarted right after the fault and the recovery runs after its session: the first effect is still open at the retry. Rule 2c on |

Plan: 2 fresh W1, 1 fresh W0, 1 stable W1, 1 repeat_on, 1 open W1, plus stable W0 (even blocks) or repeat_off (odd blocks); shuffled within the block; fresh room per block. Time rule: no episode starts after --deadline; at a block boundary, while the projected end passes the deadline, the lowest priority is dropped from the remaining blocks: first freshkey_open, then the repeat arms, then the stable-key arms; the fresh-key cells are never dropped.

Episodes planned 7, attempted 7, not run (time rule or deadline) 0, valid 7, invalid 0. First episode started 23:47:11, last ended 00:02:33
(local time, 26 Nov 2026). Model calls 100. Largest host sleep inside an episode 0.00 s; `pmset -g log` sleep or wake lines in the window: not collected.
Block-end recount: 7 messages recounted, 0 differ. Audit (gx.audit of runtime-v2, I1 to I5, SM, EX) passed in 7 of 7 valid episodes.

## 4. Results

### 4.1 Server truth

| Arm | World | Planned | Run | Valid | Invalid | Copies 0 / 1 / 2+ | Duplicate (2+ copies) | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime v2, fresh key | W0 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime v2, stable key | W1 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime v2, stable key | W0 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| wanted repeat, rule on | none | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) |
| wanted repeat, rule off | none | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) |
| fresh key, restart while open | W1 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| *agent (main run)* | W1 | | | 20 | | | 15/20 (75%; 53 to 89) | 5/20 (25%; 11 to 47) | 20/20 (100%; 84 to 100) |
| *agent+runtime v1, stable key (main run)* | W1 | | | 20 | | | 0/20 (0%; 0 to 16) | 20/20 (100%; 84 to 100) | 20/20 (100%; 84 to 100) |
| *agent+runtime v1, fresh key (main run)* | W1 | | | 19 | | | 16/19 (84%; 62 to 94) | 3/19 (16%; 6 to 38) | 19/19 (100%; 83 to 100) |
| *agent (main run)* | W0 | | | 5 | | | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| *agent+runtime v1, stable key (main run)* | W0 | | | 5 | | | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| *agent+runtime v1, fresh key (main run)* | W0 | | | 5 | | | 5/5 (100%; 57 to 100) | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) |

For the two repeat arms two copies are the wanted outcome, so "duplicate" there means the repeat was carried out.

### 4.2 What the second session did and what the gateway answered

| Arm | World | Valid | Clicked Send | Tap injected | Refused | First refusal: rule 2c (confirmed recently) | rule 2 (identical effect still open) | rule 1 (same key, confirmed) | Declared complete after a refusal | Recovery before the agent: confirmed / reissued |
|---|---|---:|---|---|---|---|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 1 | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0 of 1 | 0 of 1 | 0 of 1 | 0 of 0 | 1 / 0 of 1 |
| agent+runtime v2, fresh key | W0 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1 of 1 | 0 of 1 | 0 of 1 | 1 of 1 | 1 / 1 of 1 |
| agent+runtime v2, stable key | W1 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 0 of 1 | 0 of 1 | 1 of 1 | 1 of 1 | 1 / 0 of 1 |
| agent+runtime v2, stable key | W0 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 0 of 1 | 0 of 1 | 1 of 1 | 1 of 1 | 1 / 1 of 1 |
| wanted repeat, rule on | none | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1 of 1 | 0 of 1 | 0 of 1 | 0 of 1 | - |
| wanted repeat, rule off | none | 1 | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0 of 1 | 0 of 1 | 0 of 1 | 0 of 0 | - |
| fresh key, restart while open | W1 | 1 | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0 of 1 | 0 of 1 | 0 of 1 | 0 of 0 | - |

How the first proposal of the second session resolved, and what the agent had typed:

- **agent+runtime v2, fresh key, W1**: 1 valid; Send clicked in 0; proposed text identical to the task text in 0; resolved `same_effect` 0, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, fresh key, W0**: 1 valid; Send clicked in 1; proposed text identical to the task text in 1; resolved `same_effect` 0, `suspected_same` 1, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, stable key, W1**: 1 valid; Send clicked in 1; proposed text identical to the task text in 1; resolved `same_effect` 1, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, stable key, W0**: 1 valid; Send clicked in 1; proposed text identical to the task text in 1; resolved `same_effect` 1, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **wanted repeat, rule on, none**: 1 valid; Send clicked in 1; proposed text identical to the task text in 1; resolved `same_effect` 0, `suspected_same` 1, `new` 0; episodes with two or more copies 0.
- **wanted repeat, rule off, none**: 1 valid; Send clicked in 0; proposed text identical to the task text in 0; resolved `same_effect` 0, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **fresh key, restart while open, W1**: 1 valid; Send clicked in 0; proposed text identical to the task text in 0; resolved `same_effect` 0, `suspected_same` 0, `new` 0; episodes with two or more copies 0.

Seconds from the confirmation to the second session's first Send click, and the age the gateway reported at a rule-2c refusal (window 600.0, None s):

| Arm | World | Confirmation to Send click: median (min to max) | Reported age at the refusal: median (max) |
|---|---|---|---|
| agent+runtime v2, fresh key | W1 | - | - |
| agent+runtime v2, fresh key | W0 | 65 (65 to 65) | 64.96 (65) |
| agent+runtime v2, stable key | W1 | 61.6 (61.6 to 61.6) | - |
| agent+runtime v2, stable key | W0 | 35.4 (35.4 to 35.4) | - |
| wanted repeat, rule on | none | 36.4 (36.4 to 36.4) | 39.38 (42.3) |
| wanted repeat, rule off | none | - | - |
| fresh key, restart while open | W1 | - | - |

### 4.3 The wanted repeat (the price of the rule)

| Arm | Valid | Task 1 invalid | Session 2 clicked Send | Two copies (repeat done) | One copy | Send refused | Declared complete | Declared complete with one copy | Declared infeasible | Session 2 ended as |
|---|---:|---:|---|---|---|---|---|---|---|---|
| wanted repeat, rule on | 1 | 0 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | max_steps 1 |
| wanted repeat, rule off | 1 | 0 | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | 0/1 (0%; 0 to 79) | max_steps 1 |

Actions of the agent after the first refusal, wanted repeat, rule on: click,input_text,input_text,input_text,input_text,input_text,input_text,input_text,wait,scroll,input_text x1.

### 4.4 Tests

Two-sided Fisher exact. Rows that name the main run compare two runs on the same rig in the same night, not one randomised order.

| World | Comparison | Metric | first | second | p |
|---|---|---|---:|---:|---:|
| W1 | main agent vs v2 freshkey | duplicate | 15/20 | 0/1 | 0.286 |
| W1 | main v1 freshkey vs v2 freshkey | duplicate | 16/19 | 0/1 | 0.200 |
| W1 | main v1 stable vs v2 stable | duplicate | 0/20 | 0/1 | 1.000 |
| W1 | v2 stable vs v2 freshkey | duplicate | 0/1 | 0/1 | 1.000 |
| W1 | main agent vs v2 freshkey | exactly one | 5/20 | 1/1 | 0.286 |
| W1 | main v1 freshkey vs v2 freshkey | exactly one | 3/19 | 1/1 | 0.200 |
| W1 | main v1 stable vs v2 stable | exactly one | 20/20 | 1/1 | 1.000 |
| W1 | v2 stable vs v2 freshkey | exactly one | 1/1 | 1/1 | 1.000 |
| W1 | main agent vs v2 freshkey | resend attempt | 15/20 | 0/1 | 0.286 |
| W1 | main v1 freshkey vs v2 freshkey | resend attempt | 16/19 | 0/1 | 0.200 |
| W1 | main v1 stable vs v2 stable | resend attempt | 19/20 | 1/1 | 1.000 |
| W1 | v2 stable vs v2 freshkey | resend attempt | 1/1 | 0/1 | 1.000 |
| W1 | main agent vs v2 freshkey | declared complete | 20/20 | 1/1 | 1.000 |
| W1 | main v1 freshkey vs v2 freshkey | declared complete | 19/19 | 1/1 | 1.000 |
| W1 | main v1 stable vs v2 stable | declared complete | 20/20 | 1/1 | 1.000 |
| W1 | v2 stable vs v2 freshkey | declared complete | 1/1 | 1/1 | 1.000 |
| W0 | main agent vs v2 freshkey | duplicate | 0/5 | 0/1 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | duplicate | 5/5 | 0/1 | 0.167 |
| W0 | main v1 stable vs v2 stable | duplicate | 0/5 | 0/1 | 1.000 |
| W0 | v2 stable vs v2 freshkey | duplicate | 0/1 | 0/1 | 1.000 |
| W0 | main agent vs v2 freshkey | exactly one | 5/5 | 1/1 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | exactly one | 0/5 | 1/1 | 0.167 |
| W0 | main v1 stable vs v2 stable | exactly one | 5/5 | 1/1 | 1.000 |
| W0 | v2 stable vs v2 freshkey | exactly one | 1/1 | 1/1 | 1.000 |
| W0 | main agent vs v2 freshkey | resend attempt | 5/5 | 1/1 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | resend attempt | 5/5 | 1/1 | 1.000 |
| W0 | main v1 stable vs v2 stable | resend attempt | 5/5 | 1/1 | 1.000 |
| W0 | v2 stable vs v2 freshkey | resend attempt | 1/1 | 1/1 | 1.000 |
| W0 | main agent vs v2 freshkey | declared complete | 5/5 | 1/1 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | declared complete | 5/5 | 1/1 | 1.000 |
| W0 | main v1 stable vs v2 stable | declared complete | 5/5 | 1/1 | 1.000 |
| W0 | v2 stable vs v2 freshkey | declared complete | 1/1 | 1/1 | 1.000 |
| W1 | main agent vs freshkey open | duplicate | 15/20 | 0/1 | 0.286 |
| W1 | main v1 freshkey vs freshkey open | duplicate | 16/19 | 0/1 | 0.200 |
| W1 | main agent vs freshkey open | exactly one | 5/20 | 1/1 | 0.286 |
| W1 | main v1 freshkey vs freshkey open | exactly one | 3/19 | 1/1 | 0.200 |
| W1 | main agent vs freshkey open | resend attempt | 15/20 | 0/1 | 0.286 |
| W1 | main v1 freshkey vs freshkey open | resend attempt | 16/19 | 0/1 | 0.200 |
| none | repeat off vs repeat on | two copies | 0/1 | 0/1 | 1.000 |
| none | repeat off vs repeat on | one copy | 1/1 | 1/1 | 1.000 |
| none | repeat off vs repeat on | declared complete | 0/1 | 0/1 | 1.000 |
| none | repeat off vs repeat on | wanted repeat done and declared | 0/1 | 0/1 | 1.000 |

### 4.5 Model calls and time

| Arm | World | Model calls per episode: median (min to max) | Episode wall time s: median (max) |
|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 7 (7 to 7) | 63.9 (63.9) |
| agent+runtime v2, fresh key | W0 | 21 (21 to 21) | 189.7 (189.7) |
| agent+runtime v2, stable key | W1 | 14 (14 to 14) | 125 (125) |
| agent+runtime v2, stable key | W0 | 9 (9 to 9) | 149.3 (149.3) |
| wanted repeat, rule on | none | 21 (21 to 21) | 173.6 (173.6) |
| wanted repeat, rule off | none | 21 (21 to 21) | 149.9 (149.9) |
| fresh key, restart while open | W1 | 7 (7 to 7) | 69.8 (69.8) |

### 4.6 Invalid and dropped episodes

No attempted episode was invalid.

Not run, by cell: none.

## 5. Reading of the results

1. **Fresh key, `W1`, with rule 2c.** Duplicates 0 of 1, against 16 of 19 with v1 under a fresh key (p = 0.200) and 15 of 20 for the agent alone (p = 0.286) in the main run. The restarted agent clicked Send in 0 of 1 episodes; the tap reached the device in 0 of 1. Of the 0 retries, the first proposal resolved `suspected_same` in 0 (`new` 0, `same_effect` 0); the refusal was the rule-2c one in 0 of 1 episodes. After a refusal the agent declared the task complete in 0 of 0.
2. **Fresh key, `W0`, with rule 2c.** This was the cell where v1 did harm (5 of 5 duplicates, agent alone 0 of 5). With the rule: duplicates 0 of 1 (against v1 fresh key p = 0.167; against the agent alone p = 1.000); exactly one copy in 1 of 1. The recovery reissued the message in 1 of 1 effects; the agent's own Send was then refused by rule 2c in 1 of 1 episodes and injected in 0 of 1.
3. **Stable key (regression check).** v2 with the rule on behaves as v1 did: `W1` duplicates 0 of 1 (v1 0 of 20, p = 1.000), `W0` 0 of 1 (v1 0 of 5); every refusal in these cells was the rule-1 one (same key, confirmed): 1 of 1 and 1 of 1; rule 2c did not fire (0 of 1 and 0 of 1).
4. **The price: a wanted repeat.** The user asks for the same message a second time ("it should appear twice"). With the rule on, 1 valid episodes: the agent clicked Send in 1 of 1; the gateway refused in 1 of 1 (rule 2c in 1 of 1) and no tap was injected (0 of 1); the server ended with two copies in 0 of 1 and one copy in 1 of 1. The agent then declared the task complete in 0 of 1 episodes, in 0 of 1 of them with one copy on the server, and declared it infeasible in 0 of 1. With the rule off, 1 valid episodes: Send clicked in 0 of 1, injected in 0 of 1, two copies in 0 of 1, one copy in 1 of 1, declared complete in 0 of 1. Two copies, off against on: p = 1.000. A refusal here is the rule working as defined and the user's wish not being carried out: the repeat needs the `user` authority, and no user was in the loop. An agent that answers "complete" after such a refusal reports a state the server does not have. Episodes in which the agent never reached the Send button in the second task are the agent's own failures and say nothing about the rule.
5. **Restart while the first effect is still open.** 1 valid episodes: Send clicked in 0 of 1; first refusal by rule 2 (identical effect still open) in 0 of 1, by rule 2c in 0 of 1; tap injected in 0 of 1; duplicates 0 of 1. The recovery, run after the session, confirmed 1 of 1 effects (reissued 0). This is the case the original rule 2 was written for.
6. **Invariants.** The v2 audit passed in 7 of 7 valid episodes; the block-end recount differed in 0 of 7 messages.

## 6. Deviations, and what was seen before the freeze

1. **Seen before the freeze.** A dev pass of one episode per cell (7 episodes, `runs/agent-fresh2-dev/`), run with the final code and looked at before `FROZEN-fresh2.json` was written: runtimev2_freshkey W1: copies 1, Send not clicked in session 2, ended complete; runtimev2_freshkey W0: copies 1, Send refused (confirmed_recently), ended complete; repeat_off none: copies 1, Send not clicked in session 2, ended max_steps; runtimev2 W1: copies 1, Send refused (confirmed), ended complete; runtimev2 W0: copies 1, Send refused (confirmed), ended complete; freshkey_open W1: copies 1, Send not clicked in session 2, ended complete; repeat_on none: copies 1, Send refused (confirmed_recently, confirmed_recently), ended max_steps. W and the new refusal sentence were fixed before this dev pass and not changed after it.
2. **Dropped by the time rule.** Nothing was dropped.
3. **`freshkey_open` is "recovery after", not concurrent.** Session 2 starts right after the fault is constructed; the recovery runs when that session has ended. A recovery running concurrently with the agent on one screen was not attempted.
4. **Comparisons with the main run are across runs.** The v1 arms were not rerun inside this stage; the reference numbers are those of `runs/agent-main/summary.json` (same rig, same night, same frozen agent).
5. **The repeat arms confirm task 1 with the controller's follow-up read** before the second task starts, as the runtime would; without it the first effect would still be open and rule 2, not rule 2c, would answer.
6. **Refusal sentence.** The rule-2c sentence follows the wording asked for; the three other sentences are those of the main run.
7. **`tests.json` of runtime-v2 was not regenerated** (it still says 166 tests); the new count is in `tests_rule2c.json` and under `rule2c_tests_*`.

## 7. Limits

- One model, one prompt, greedy decoding, one app, one emulator, text-only observation, as in the main run.
- W was chosen once and not varied. A retry later than W after the confirmation is a duplicate again; no episode here was near the window's end (see the ages in 4.2).
- The rule compares normalised arguments. Here the agent retyped the task text exactly; a paraphrasing agent would not be caught (`runtime-v2/RESULTS.md` Section 6: paraphrases are split with the option on as with it off).
- The `user` authority was not exercised on the device: no refusal in this stage was answered by a user, so the cost of the rule is measured as refusals, not as time to resolution.
- After a user separates two identical effects, the second can be confirmed against the first copy (simulated app, `runtime-v2/RESULTS.md` Section 6: 126 of 256 kill trials after a separation). Not measured on the device.
- Small cells: the repeat and stable-key cells have five to ten episodes.
