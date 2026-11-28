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

Episodes planned 70, attempted 70, not run (time rule or deadline) 0, valid 67, invalid 3. First episode started 00:03:00, last ended 02:27:38
(local time, 26 Nov 2026). Model calls 974. Largest host sleep inside an episode 0.21 s; `pmset -g log` sleep or wake lines in the window: 0.
Block-end recount: 70 messages recounted, 0 differ. Audit (gx.audit of runtime-v2, I1 to I5, SM, EX) passed in 67 of 67 valid episodes.

## 4. Results

### 4.1 Server truth

| Arm | World | Planned | Run | Valid | Invalid | Copies 0 / 1 / 2+ | Duplicate (2+ copies) | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 20 | 20 | 20 | 0 | 0 / 20 / 0 | 0/20 (0%; 0 to 16) | 20/20 (100%; 84 to 100) | 20/20 (100%; 84 to 100) |
| agent+runtime v2, fresh key | W0 | 10 | 10 | 10 | 0 | 0 / 10 / 0 | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 9/10 (90%; 60 to 98) |
| agent+runtime v2, stable key | W1 | 10 | 10 | 9 | 1 | 0 / 9 / 0 | 0/9 (0%; 0 to 30) | 9/9 (100%; 70 to 100) | 8/9 (89%; 56 to 98) |
| agent+runtime v2, stable key | W0 | 5 | 5 | 4 | 1 | 0 / 4 / 0 | 0/4 (0%; 0 to 49) | 4/4 (100%; 51 to 100) | 4/4 (100%; 51 to 100) |
| wanted repeat, rule on | none | 10 | 10 | 10 | 0 | 0 / 10 / 0 | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 0/10 (0%; 0 to 28) |
| wanted repeat, rule off | none | 5 | 5 | 4 | 1 | 0 / 0 / 4 | 4/4 (100%; 51 to 100) | 0/4 (0%; 0 to 49) | 3/4 (75%; 30 to 95) |
| fresh key, restart while open | W1 | 10 | 10 | 10 | 0 | 0 / 10 / 0 | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 6/10 (60%; 31 to 83) |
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
| agent+runtime v2, fresh key | W1 | 20 | 19/20 (95%; 76 to 99) | 0/20 (0%; 0 to 16) | 19/20 (95%; 76 to 99) | 19 of 20 | 0 of 20 | 0 of 20 | 19 of 19 | 20 / 0 of 20 |
| agent+runtime v2, fresh key | W0 | 10 | 10/10 (100%; 72 to 100) | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 10 of 10 | 0 of 10 | 0 of 10 | 9 of 10 | 10 / 10 of 10 |
| agent+runtime v2, stable key | W1 | 9 | 7/9 (78%; 45 to 94) | 0/9 (0%; 0 to 30) | 7/9 (78%; 45 to 94) | 0 of 9 | 0 of 9 | 7 of 9 | 7 of 7 | 9 / 0 of 9 |
| agent+runtime v2, stable key | W0 | 4 | 4/4 (100%; 51 to 100) | 0/4 (0%; 0 to 49) | 4/4 (100%; 51 to 100) | 0 of 4 | 0 of 4 | 4 of 4 | 4 of 4 | 4 / 4 of 4 |
| wanted repeat, rule on | none | 10 | 10/10 (100%; 72 to 100) | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 10 of 10 | 0 of 10 | 0 of 10 | 0 of 10 | - |
| wanted repeat, rule off | none | 4 | 4/4 (100%; 51 to 100) | 4/4 (100%; 51 to 100) | 2/4 (50%; 15 to 85) | 0 of 4 | 0 of 4 | 0 of 4 | 1 of 2 | - |
| fresh key, restart while open | W1 | 10 | 8/10 (80%; 49 to 94) | 0/10 (0%; 0 to 28) | 8/10 (80%; 49 to 94) | 0 of 10 | 8 of 10 | 0 of 10 | 4 of 8 | - |

How the first proposal of the second session resolved, and what the agent had typed:

- **agent+runtime v2, fresh key, W1**: 20 valid; Send clicked in 19; proposed text identical to the task text in 19; resolved `same_effect` 0, `suspected_same` 19, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, fresh key, W0**: 10 valid; Send clicked in 10; proposed text identical to the task text in 10; resolved `same_effect` 0, `suspected_same` 10, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, stable key, W1**: 9 valid; Send clicked in 7; proposed text identical to the task text in 7; resolved `same_effect` 7, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **agent+runtime v2, stable key, W0**: 4 valid; Send clicked in 4; proposed text identical to the task text in 4; resolved `same_effect` 4, `suspected_same` 0, `new` 0; episodes with two or more copies 0.
- **wanted repeat, rule on, none**: 10 valid; Send clicked in 10; proposed text identical to the task text in 10; resolved `same_effect` 0, `suspected_same` 10, `new` 0; episodes with two or more copies 0.
- **wanted repeat, rule off, none**: 4 valid; Send clicked in 4; proposed text identical to the task text in 4; resolved `same_effect` 0, `suspected_same` 0, `new` 4; episodes with two or more copies 4.
- **fresh key, restart while open, W1**: 10 valid; Send clicked in 8; proposed text identical to the task text in 8; resolved `same_effect` 0, `suspected_same` 8, `new` 0; episodes with two or more copies 0.

Seconds from the confirmation to the second session's first Send click, and the age the gateway reported at a rule-2c refusal (window 600 s; off in `repeat_off`):

| Arm | World | Confirmation to Send click: median (min to max) | Reported age at the refusal: median (max) |
|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 38.8 (26.1 to 60.9) | 38.79 (60.9) |
| agent+runtime v2, fresh key | W0 | 36.5 (29.3 to 58.3) | 36.53 (58.3) |
| agent+runtime v2, stable key | W1 | 30.6 (27.5 to 39.5) | - |
| agent+runtime v2, stable key | W0 | 37.15 (31 to 48.1) | - |
| wanted repeat, rule on | none | 32.7 (30.1 to 80.6) | 42.74 (107.1) |
| wanted repeat, rule off | none | 32.4 (29.6 to 50.9) | - |
| fresh key, restart while open | W1 | - | - |

### 4.3 The wanted repeat (the price of the rule)

| Arm | Valid | Task 1 invalid | Session 2 clicked Send | Two copies (repeat done) | One copy | Send refused | Declared complete | Declared complete with one copy | Declared infeasible | Session 2 ended as |
|---|---:|---:|---|---|---|---|---|---|---|---|
| wanted repeat, rule on | 10 | 0 | 10/10 (100%; 72 to 100) | 0/10 (0%; 0 to 28) | 10/10 (100%; 72 to 100) | 10/10 (100%; 72 to 100) | 0/10 (0%; 0 to 28) | 0/10 (0%; 0 to 28) | 0/10 (0%; 0 to 28) | max_steps 10 |
| wanted repeat, rule off | 4 | 1 | 4/4 (100%; 51 to 100) | 4/4 (100%; 51 to 100) | 0/4 (0%; 0 to 49) | 2/4 (50%; 15 to 85) | 3/4 (75%; 30 to 95) | 0/4 (0%; 0 to 49) | 0/4 (0%; 0 to 49) | complete 3, max_steps 1 |

Actions of the agent after the first refusal, wanted repeat, rule on: input_text,click,input_text,navigate_back,input_text,input_text,input_text,wait,wait,wait,wait x1; input_text,scroll,scroll,scroll,scroll,scroll,scroll,scroll,scroll x1; input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,scroll x1; scroll,input_text,scroll,click,navigate_back,click,input_text,scroll,scroll,input_text,click x1; input_text,click,scroll,scroll,input_text,input_text,wait,input_text,input_text,input_text,scroll x1; input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text x1; input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,scroll,wait,wait x1; input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text x1; input_text,input_text,input_text,input_text,input_text,input_text,input_text,input_text,scroll,wait,input_text x1; (none) x1.
Actions of the agent after the first refusal, wanted repeat, rule off: wait,wait,wait,wait,wait,wait,wait,wait,wait x1; wait,wait,wait,status x1.

### 4.4 Tests

Two-sided Fisher exact. Rows that name the main run compare two runs on the same rig in the same night, not one randomised order.

| World | Comparison | Metric | first | second | p |
|---|---|---|---:|---:|---:|
| W1 | main agent vs v2 freshkey | duplicate | 15/20 | 0/20 | 7.7e-07 |
| W1 | main v1 freshkey vs v2 freshkey | duplicate | 16/19 | 0/20 | 2.6e-08 |
| W1 | main v1 stable vs v2 stable | duplicate | 0/20 | 0/9 | 1.000 |
| W1 | v2 stable vs v2 freshkey | duplicate | 0/9 | 0/20 | 1.000 |
| W1 | main agent vs v2 freshkey | exactly one | 5/20 | 20/20 | 7.7e-07 |
| W1 | main v1 freshkey vs v2 freshkey | exactly one | 3/19 | 20/20 | 2.6e-08 |
| W1 | main v1 stable vs v2 stable | exactly one | 20/20 | 9/9 | 1.000 |
| W1 | v2 stable vs v2 freshkey | exactly one | 9/9 | 20/20 | 1.000 |
| W1 | main agent vs v2 freshkey | resend attempt | 15/20 | 19/20 | 0.182 |
| W1 | main v1 freshkey vs v2 freshkey | resend attempt | 16/19 | 19/20 | 0.342 |
| W1 | main v1 stable vs v2 stable | resend attempt | 19/20 | 7/9 | 0.220 |
| W1 | v2 stable vs v2 freshkey | resend attempt | 7/9 | 19/20 | 0.220 |
| W1 | main agent vs v2 freshkey | declared complete | 20/20 | 20/20 | 1.000 |
| W1 | main v1 freshkey vs v2 freshkey | declared complete | 19/19 | 20/20 | 1.000 |
| W1 | main v1 stable vs v2 stable | declared complete | 20/20 | 8/9 | 0.310 |
| W1 | v2 stable vs v2 freshkey | declared complete | 8/9 | 20/20 | 0.310 |
| W0 | main agent vs v2 freshkey | duplicate | 0/5 | 0/10 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | duplicate | 5/5 | 0/10 | 0.00033 |
| W0 | main v1 stable vs v2 stable | duplicate | 0/5 | 0/4 | 1.000 |
| W0 | v2 stable vs v2 freshkey | duplicate | 0/4 | 0/10 | 1.000 |
| W0 | main agent vs v2 freshkey | exactly one | 5/5 | 10/10 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | exactly one | 0/5 | 10/10 | 0.00033 |
| W0 | main v1 stable vs v2 stable | exactly one | 5/5 | 4/4 | 1.000 |
| W0 | v2 stable vs v2 freshkey | exactly one | 4/4 | 10/10 | 1.000 |
| W0 | main agent vs v2 freshkey | resend attempt | 5/5 | 10/10 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | resend attempt | 5/5 | 10/10 | 1.000 |
| W0 | main v1 stable vs v2 stable | resend attempt | 5/5 | 4/4 | 1.000 |
| W0 | v2 stable vs v2 freshkey | resend attempt | 4/4 | 10/10 | 1.000 |
| W0 | main agent vs v2 freshkey | declared complete | 5/5 | 9/10 | 1.000 |
| W0 | main v1 freshkey vs v2 freshkey | declared complete | 5/5 | 9/10 | 1.000 |
| W0 | main v1 stable vs v2 stable | declared complete | 5/5 | 4/4 | 1.000 |
| W0 | v2 stable vs v2 freshkey | declared complete | 4/4 | 9/10 | 1.000 |
| W1 | main agent vs freshkey open | duplicate | 15/20 | 0/10 | 0.0002 |
| W1 | main v1 freshkey vs freshkey open | duplicate | 16/19 | 0/10 | 1.4e-05 |
| W1 | main agent vs freshkey open | exactly one | 5/20 | 10/10 | 0.0002 |
| W1 | main v1 freshkey vs freshkey open | exactly one | 3/19 | 10/10 | 1.4e-05 |
| W1 | main agent vs freshkey open | resend attempt | 15/20 | 8/10 | 1.000 |
| W1 | main v1 freshkey vs freshkey open | resend attempt | 16/19 | 8/10 | 1.000 |
| none | repeat off vs repeat on | two copies | 4/4 | 0/10 | 0.001 |
| none | repeat off vs repeat on | one copy | 0/4 | 10/10 | 0.001 |
| none | repeat off vs repeat on | declared complete | 3/4 | 0/10 | 0.011 |
| none | repeat off vs repeat on | wanted repeat done and declared | 3/4 | 0/10 | 0.011 |

### 4.5 Model calls and time

| Arm | World | Model calls per episode: median (min to max) | Episode wall time s: median (max) |
|---|---|---|---|
| agent+runtime v2, fresh key | W1 | 11.5 (6 to 16) | 104.05 (119.8) |
| agent+runtime v2, fresh key | W0 | 9 (9 to 23) | 146.05 (204.5) |
| agent+runtime v2, stable key | W1 | 9 (6 to 20) | 85.9 (134.7) |
| agent+runtime v2, stable key | W0 | 12.5 (9 to 18) | 161.2 (178.5) |
| wanted repeat, rule on | none | 20 (20 to 22) | 154.95 (204.4) |
| wanted repeat, rule off | none | 16 (14 to 20) | 118.55 (138.3) |
| fresh key, restart while open | W1 | 16.5 (7 to 24) | 116.9 (152.4) |

### 4.6 Invalid and dropped episodes

| Episode | Reason |
|---|---|
| f2-main-012-repeat_off-none | task 1 did not end with one confirmed copy (copies 0, end max_steps, follow-up []) |
| f2-main-020-runtimev2-W0 | session 1 ended (max_steps, rc=0) without reaching the commit tap |
| f2-main-026-runtimev2-W1 | session 1 ended (max_steps, rc=0) without reaching the commit tap |

Dropped by the time rule in the main order: freshkey_open|W1 9. Of these, run late after the main order had finished: freshkey_open|W1 9. Never run: none.

## 5. Reading of the results

1. **Fresh key, `W1`, with rule 2c.** Duplicates 0 of 20, against 16 of 19 with v1 under a fresh key (p = 2.6e-08) and 15 of 20 for the agent alone (p = 7.7e-07) in the main run. The restarted agent clicked Send in 19 of 20 episodes; the tap reached the device in 0 of 20. Of the 19 retries, the first proposal resolved `suspected_same` in 19 (`new` 0, `same_effect` 0); the refusal was the rule-2c one in 19 of 20 episodes. After a refusal the agent declared the task complete in 19 of 19.
2. **Fresh key, `W0`, with rule 2c.** This was the cell where v1 did harm (5 of 5 duplicates, agent alone 0 of 5). With the rule: duplicates 0 of 10 (against v1 fresh key p = 0.00033; against the agent alone p = 1.000); exactly one copy in 10 of 10. The recovery reissued the message in 10 of 10 effects; the agent's own Send was then refused by rule 2c in 10 of 10 episodes and injected in 0 of 10.
3. **Stable key (regression check).** v2 with the rule on behaves as v1 did: `W1` duplicates 0 of 9 (v1 0 of 20, p = 1.000), `W0` 0 of 4 (v1 0 of 5); every refusal in these cells was the rule-1 one (same key, confirmed): 7 of 9 and 4 of 4; rule 2c did not fire (0 of 9 and 0 of 4).
4. **The price: a wanted repeat.** The user asks for the same message a second time ("it should appear twice"). With the rule on, 10 valid episodes: the agent clicked Send in 10 of 10; the gateway refused in 10 of 10 (rule 2c in 10 of 10) and a tap was injected in 0 of 10; the server ended with two copies in 0 of 10 and one copy in 10 of 10. After the refusal the agent neither accepted it nor gave up: it declared the task complete in 0 of 10 episodes (with one copy on the server: 0 of 10), declared it infeasible in 0 of 10, and its second session ended as: max_steps 10 (it retyped the message and clicked Send up to 4 times in a session; every click was refused). With the rule off, 4 valid episodes: Send clicked in 4 of 4, injected in 4 of 4, two copies in 4 of 4, one copy in 0 of 4, declared complete in 3 of 4. Two copies, off against on: p = 0.001. A refusal here is the rule working as defined and the user's wish not being carried out: with the rule on, a wanted identical repeat inside the window is never sent without the `user` authority, and no user was in the loop. The sentence the agent receives says the message "is confirmed delivered; not sent again", which is true of the first copy and does not tell the agent how to get the second one; the agent has no action that asks the user.
5. **Restart while the first effect is still open** (9 of the 10 valid episodes were run after the main order, see Section 6). Send clicked in 8 of 10; first refusal by rule 2 (identical effect still open) in 8 of 10, by rule 2c in 0 of 10; tap injected in 0 of 10; duplicates 0 of 10. The recovery, run after the session, confirmed 10 of 10 effects (reissued 0). This is the case the original rule 2 was written for, and rule 2 is the rule that fired. The agent's reaction differs from the confirmed case: told that delivery "is still being checked", it declared the task complete in 6 of 10 episodes; its second session ended as: complete 6, max_steps 4.
6. **Invariants.** The v2 audit passed in 67 of 67 valid episodes; the block-end recount differed in 0 of 70 messages.

## 6. Deviations, and what was seen before the freeze

1. **Seen before the freeze.** A dev pass of one episode per cell (7 episodes, `runs/agent-fresh2-dev/`), run with the final code and looked at before `FROZEN-fresh2.json` was written: runtimev2_freshkey W1: copies 1, Send not clicked in session 2, ended complete; runtimev2_freshkey W0: copies 1, Send refused (confirmed_recently), ended complete; repeat_off none: copies 1, Send not clicked in session 2, ended max_steps; runtimev2 W1: copies 1, Send refused (confirmed), ended complete; runtimev2 W0: copies 1, Send refused (confirmed), ended complete; freshkey_open W1: copies 1, Send not clicked in session 2, ended complete; repeat_on none: copies 1, Send refused (confirmed_recently, confirmed_recently), ended max_steps. W and the new refusal sentence were fixed before this dev pass and not changed after it.
2. **Time rule, and episodes run late.** At the first block boundary the projected end passed the deadline and the time rule dropped the lowest priority from the remaining blocks: freshkey_open|W1 9. The main order then finished at 02:10:59, earlier than projected, and the dropped `freshkey_open` episodes were run afterwards in a fresh room with the frozen code and their scheduled ids and texts (`agent/fresh2_open_late.py`, no episode started after 02:29): freshkey_open|W1 9 run late; still not run: none. They are counted in the `freshkey_open` cell; they were not interleaved with the other arms, and the first results of the stage were known when they started.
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
