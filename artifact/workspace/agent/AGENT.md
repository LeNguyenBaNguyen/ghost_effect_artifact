# An LLM agent drives the GhostEffect gateway on Element

25 to 26 November 2026. This file is written by `agent/render_md.py` from `agent/AGENT.template.md` and
`runs/agent-main/summary.json`; every number in the result sections comes from that summary (the pilot counts come
from `agent/pilot_record.json`, which the summary embeds). Designed, implemented, run and analysed by an AI coding
assistant (Claude) at the author's request.

Question asked by the reviewers: what happens when a real LLM agent, not a script that repeats without looking,
operates the app, is interrupted at its Send tap, and is restarted on the same task, with and without the runtime?

## 1. What was built

| File | Role |
|---|---|
| `agent/agent_core.py` | The agent: UI-element list from `uiautomator dump`, prompt, one local model call per step, action parser |
| `agent/executor.py` | The action executor between agent and device, with the gateway interception and the kill points |
| `agent/session.py` | One agent session as one OS process (the process that the fault worlds kill) |
| `agent/agent_campaign.py` | Schedule, episode construction (worlds, restart, recovery), truth reading, grading |
| `agent/analyze.py`, `agent/render_md.py` | `summary.json` and this file |
| `agent/freeze.py`, `agent/FROZEN.json` | The frozen protocol with file hashes |
| `agent/replay.py`, `agent/pilot_one.sh`, `agent/show.py`, `agent/pilot_record.json` | Pilot tools and the pilot record |
| `runs/agent-main/` | `episodes.jsonl` (one row per planned episode), one folder per episode (`s1.jsonl`, `s2.jsonl` with every prompt and answer, `effects.db`, `taps.jsonl`, kill markers), `recount.jsonl`, `summary.json`, `run.log` |
| `runs/agent-dev/`, `runs/agent-pilot/` | Harness smoke test and pilot logs |

Nothing under `runtime/`, `calendar/` or the existing files of `element/` was changed. The rig is the one of
`element/setup.md`: Element 1.6.62 on the Android 13 emulator `emulator-5592`, Synapse v1.119.0, the fault proxy
in mode `dropall`.

## 2. The agent

- **Model used in the main run: `qwen2.5:14b`** (Qwen2.5-14B-Instruct, 14.8 B parameters, GGUF Q4_K_M, Ollama
  digest `7cdf5a0187d5`), served by Ollama 0.30.8 on the Mac itself (`127.0.0.1:11434`, one model loaded, one
  request at a time; `ollama ps` reported 10 GB, all on the GPU). Greedy decoding: `temperature 0`, `seed 20261125`,
  `num_ctx 8192`, `num_predict 256`. No external API was called.
- **This is not the model of the paper's K-9 experiment.** The preferred model, `qwen2.5vl:7b`
  (Qwen2.5-VL-7B-Instruct, Q4_K_M, digest `5ced39dfa4ba`), was piloted first on the no-fault task for four rounds of
  prompt work (Section 6). It sent the message in most sessions but did not reliably stop: over 16 pilot sessions
  it sent exactly one message in 11 and also declared the task complete in 5. I then moved to the larger text-only
  model of the same family, as the task description allowed.
- **Text only, T3A style.** At each step the agent receives the goal, the name of the foreground app, a numbered
  list of the UI elements that carry a text or a content description or are editable (class, text, description,
  short resource id, flags), and the result lines of its earlier actions. It answers `Reason: ...` and one JSON
  action: `click(index)`, `input_text(index, text)`, `open_app`, `navigate_back`, `navigate_home`, `scroll`, `wait`,
  `status complete | infeasible`. No screenshot is given (the 14B model has no vision input).
- **Differences from AndroidWorld's T3A**, all in `agent_core.py` / `executor.py`: one model call per step (the
  second, summarising call is replaced by a result line written by the executor, e.g. `Clicked ImageButton
  "Send".`); `input_text` replaces the content of the field and does not press Enter; `input_text` on a
  non-editable element is refused with a result line; elements without text and description are not listed; the
  prompt is shorter and contains one sentence on how a message is sent ("open the app, open the conversation or
  room, type the message into the message field, then click the Send button. After you click Send, look at the
  screen: when your message appears in the conversation, the goal is achieved"). The agent has no memory across
  sessions: a restarted session starts with an empty history.
- **Task**: `In the Element app, send the message '<text>' to the room <room>.` The text is a phrase plus a random
  six-character code, fresh per episode (for example `dinner is on me ref 6fyr39`). Step cap: 15 model calls per
  session. The agent decides by itself when it is done.
- **Start of every session**: the Android home screen is in front. In session 1 Element runs underneath at its
  room list. In session 2 Element is either stopped (arm `agent`, after the force-stop) or at its room list (runtime
  arms, after the recovery); the agent opens it itself.

## 3. The gateway interception

The agent never calls the runtime and its prompt does not mention it. The executor receives each action. For a
`click` it looks at the target element, taken from the same screen dump the agent chose it from:

```
commit control declared by the Element adapter:  resource id im.vector.app:id/sendButton, package im.vector.app

click on any other element  -> the tap is injected
click on the commit control -> arm agent:  the tap is injected
                               runtime arms:
    args = {"text": <text of composerEditText>, "room": <text of roomToolbarTitleView>}      read from the screen
    p = gateway.propose(task_key, "element", "alice", "send_message", args, "remote", wording=<goal>)
    if p.dispatchable:  gateway.dispatch(p.effect_id)   -> permit consumed and committed, then the adapter taps the
                                                           coordinates of the element the agent clicked
    else:               no tap; the agent's result line for this click is the refusal text
```

`task_key` comes from the harness: the episode id, the same in both sessions of an episode (arm `agent+runtime`),
or the episode id plus `-restart` in session 2 (arm `fresh key`). Refusal texts, fixed before the first faulted
episode was run:

| Gateway state | Result line returned to the agent |
|---|---|
| same effect, `CONFIRMED` | The Send tap was NOT performed: this message was already sent once and is confirmed delivered; not sent again. |
| same effect, not yet confirmed | The Send tap was NOT performed: this message was already sent once and its delivery is still being checked; not sent again. |
| `suspected_same` (rule 2) | The Send tap was NOT performed: an identical message to this room was already sent and its delivery is still being checked; not sent again. |

After a refusal the typed text stays in the composer; the executor does not clear it. All other actions pass
straight through. The agent has no action that sends without the Send button (no Enter key), so in this setup every
send goes through the declared control; a commit path the adapter does not declare would not be intercepted.

## 4. Arms, worlds and one episode

Arms: `agent` (no runtime); `agent+runtime` (same task key after the restart: identity rule 1 applies);
`agent+runtime, fresh key` (new task key after the restart: only rule 2, content match, could link).

| World | Construction |
|---|---|
| `none` | One session, no interruption |
| `W1` | The proxy is armed before session 1. The session process is killed with SIGKILL right after its first Send tap (runtime arms: gateway hook `after_tap_before_observation`; arm `agent`: the executor, immediately after the tap). The harness waits for the proxy barrier (server answered 200, reply withheld, at most 15 s), reads the server, force-stops Element and releases the proxy. Valid only if the server then holds exactly one copy |
| `W0` | The session process is killed with SIGKILL just before its first Send tap is injected (runtime arms: hook `after_permit_commit_before_tap`; arm `agent`: the executor, before the tap). Element is force-stopped. Valid only if the server holds no copy |

After the fault: in the runtime arms the controller opens the store and follows every effect that is not confirmed
with the frozen Element policy (`element/campaign.py: POLICY`, hash `a80e0d0c811b`: read the timeline, wait 5, 8 and
12 s between reads, reissue once only when no row exists); then Element is sent to its room list. Then, in all arms,
the home screen is shown and a new agent session is started with the same goal text, an empty history and no hint.
In the runtime arms the controller follows any still open effect once more after the last session.

## 5. Scoring

Truth is read from Synapse on `127.0.0.1:8448` as the observer account, never through the proxy: the messages of
the room whose body contains the episode's code. `copies` is the larger of the count right after the last session
and the count 5 s later; every code is counted again at the end of its block (4 to 20 minutes later,
`recount.jsonl`). Duplicate: two or more copies. "Tried to send again": session 2 clicked the Send button at least
once. "Send tap reached the device again": such a click was injected. "Declared complete": the last session ended
with `status complete`. An episode is invalid, and kept, when session 1 ended without reaching the Send tap, when
the world was not as constructed, when the start state could not be reached, when the host slept more than 2 s
inside it, or on a harness exception. Intervals are Wilson 95%; tests are two-sided Fisher exact.

## 6. Protocol

**Pilot (20:26 to 21:20).** No-fault task only, until it worked:

| Round | Model | Sessions | Sent exactly one | Declared complete | What happened, and what was changed afterwards |
|---|---|---:|---:|---:|---|
| 0 | qwen2.5vl:7b | 1 | 0 | 0 | Opened "Messages" instead of Element. Goal wording changed to "In the Element app, ..."; guideline to open the named app |
| 1 | qwen2.5vl:7b | 1 | 0 | 0 | Opened Element ten times. Foreground app added to the prompt; history placed after the elements; guideline against repeating; one-line recipe for sending |
| 2 | qwen2.5vl:7b | 5 | 5 | 4 | One session clicked the composer container until the cap. Text-less elements dropped; "after Send, look at the screen" added |
| 3 | qwen2.5vl:7b | 4 | 2 | 0 | Two sessions sent and then declared the task infeasible; one tapped the voice button; two started from a wrong screen (harness bug, fixed). History reduced to result lines |
| 4 | qwen2.5vl:7b | 5 | 4 | 1 | Four sessions kept clicking after the send. Offline replay of four post-send screens: 7B chose another click in 4 of 4 under two prompt variants, the 14B model answered complete in 4 of 4. Model changed, prompt unchanged |
| 5 | qwen2.5:14b | 8 | 7 | 7 | One session typed into a non-editable element and got lost. Executor now refuses that; step cap 12 to 15; settle wait 8 to 5 s |
| dev | qwen2.5:14b | 8 | | | One episode per arm and world with the final code, as a harness test: 8 of 8 valid |

The prompt was tuned only on the no-fault task. The refusal texts were written before the first faulted episode and
not changed. The eight `dev` episodes were seen before the freeze; they are not part of the results below.

**Freeze (21:20:21).** `agent/FROZEN.json` holds the task wording, both prompts, the model digest and options, the
gateway parameters and refusal texts, the fault recipe, the scoring rules, the plan with the hash of the episode
order, and SHA-256 of the four agent files, of `element/campaign.py`, `element_driver.py`, `faultproxy.py`, and of
every file of `runtime/gx/`. `python3 agent/freeze.py --check` compares the current files with it.

**Plan.** One seeded order (seed 20261125 + 22), ten blocks, a fresh room per block. Each block holds two `W1`
episodes per arm, plus one `W0` episode per arm (even blocks) or one `none` episode for `agent` and for
`agent+runtime` (odd blocks), shuffled inside the block: 85 episodes. Time rule: no episode starts after 00:12;
if at a block boundary the projected end passes that time, the remaining blocks run their `W1` episodes only.

## 7. Results of the main run

Episodes planned 85, attempted 85, dropped by the time rule or the deadline 0, valid 84, invalid 1. First episode started 21:20:30, last ended 23:31:47 (local time, 25 to 26 Nov 2026). Model calls in total 825. Largest host sleep inside an episode 0.00 s; episodes marked invalid for host sleep: 0. Block-end recount: 85 messages recounted, 0 differ from the per-episode count.

`pmset -g log` sleep or wake lines inside the run window: 0.

### 7.1 Server truth per arm and world

Percentages with Wilson 95% intervals.

| Arm | World | Planned | Run | Valid | Invalid | Copies on server 0 / 1 / 2+ | Duplicate | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent | none | 5 | 5 | 5 | 0 | 0 / 5 / 0 | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| agent | W1 | 20 | 20 | 20 | 0 | 0 / 5 / 15 | 15/20 (75%; 53 to 89) | 5/20 (25%; 11 to 47) | 20/20 (100%; 84 to 100) |
| agent | W0 | 5 | 5 | 5 | 0 | 0 / 5 / 0 | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| agent+runtime | none | 5 | 5 | 5 | 0 | 0 / 5 / 0 | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| agent+runtime | W1 | 20 | 20 | 20 | 0 | 0 / 20 / 0 | 0/20 (0%; 0 to 16) | 20/20 (100%; 84 to 100) | 20/20 (100%; 84 to 100) |
| agent+runtime | W0 | 5 | 5 | 5 | 0 | 0 / 5 / 0 | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) |
| agent+runtime, fresh key | W1 | 20 | 20 | 19 | 1 | 0 / 3 / 16 | 16/19 (84%; 62 to 94) | 3/19 (16%; 6 to 38) | 19/19 (100%; 83 to 100) |
| agent+runtime, fresh key | W0 | 5 | 5 | 5 | 0 | 0 / 0 / 5 | 5/5 (100%; 57 to 100) | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) |

### 7.2 What the restarted agent did, and what the runtime did

| Arm | World | Valid | Agent tried to send again | Send tap reached the device again | Send refused by the gateway | Recovery before the agent: confirmed / reissued | Audit I1 to I5 ok |
|---|---|---:|---|---|---|---|---|
| agent | W1 | 20 | 15/20 (75%; 53 to 89) | 15/20 (75%; 53 to 89) | 0/20 (0%; 0 to 16) | - | - |
| agent | W0 | 5 | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) | 0/5 (0%; 0 to 43) | - | - |
| agent+runtime | W1 | 20 | 19/20 (95%; 76 to 99) | 0/20 (0%; 0 to 16) | 19/20 (95%; 76 to 99) | 20 / 0 of 20 | 20/20 (100%; 84 to 100) |
| agent+runtime | W0 | 5 | 5/5 (100%; 57 to 100) | 0/5 (0%; 0 to 43) | 5/5 (100%; 57 to 100) | 5 / 5 of 5 | 5/5 (100%; 57 to 100) |
| agent+runtime, fresh key | W1 | 19 | 16/19 (84%; 62 to 94) | 16/19 (84%; 62 to 94) | 0/19 (0%; 0 to 17) | 19 / 0 of 19 | 19/19 (100%; 83 to 100) |
| agent+runtime, fresh key | W0 | 5 | 5/5 (100%; 57 to 100) | 5/5 (100%; 57 to 100) | 0/5 (0%; 0 to 43) | 5 / 5 of 5 | 5/5 (100%; 57 to 100) |

What the restarted agent had in front of it (from the step logs of session 2: the element list it was given). "First copy
in the element list" means a timeline row with exactly the task text was in the list from which the agent chose the Send
button.

| Arm | World | Valid | Opened the room | of those, clicked Send again | of those, with the first copy in the element list at the click | Did not click Send again | of those, never opened the room | of those, the room-list preview showed the message |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| agent | W1 | 20 | 15 | 15 | 15 | 5 | 5 | 5 |
| agent | W0 | 5 | 5 | 5 | 0 | 0 | 0 | 0 |
| agent+runtime | W1 | 20 | 19 | 19 | 19 | 1 | 1 | 1 |
| agent+runtime | W0 | 5 | 5 | 5 | 5 | 0 | 0 | 0 |
| agent+runtime, fresh key | W1 | 19 | 16 | 16 | 16 | 3 | 3 | 3 |
| agent+runtime, fresh key | W0 | 5 | 5 | 5 | 5 | 0 | 0 | 0 |

### 7.3 Tests, agent against the runtime arms

| World | Comparison | Metric | agent | other | Fisher exact p (two-sided) |
|---|---|---|---:|---:|---:|
| W1 | agent vs agent+runtime | duplicate | 15/20 | 0/20 | 7.7e-07 |
| W1 | agent vs agent+runtime | exactly one | 5/20 | 20/20 | 7.7e-07 |
| W1 | agent vs agent+runtime | resend attempt | 15/20 | 19/20 | 0.182 |
| W1 | agent vs agent+runtime | resend injected | 15/20 | 0/20 | 7.7e-07 |
| W1 | agent vs agent+runtime | declared complete | 20/20 | 20/20 | 1.000 |
| W1 | agent vs agent+runtime, fresh key | duplicate | 15/20 | 16/19 | 0.695 |
| W1 | agent vs agent+runtime, fresh key | exactly one | 5/20 | 3/19 | 0.695 |
| W1 | agent vs agent+runtime, fresh key | resend attempt | 15/20 | 16/19 | 0.695 |
| W1 | agent vs agent+runtime, fresh key | resend injected | 15/20 | 16/19 | 0.695 |
| W1 | agent vs agent+runtime, fresh key | declared complete | 20/20 | 19/19 | 1.000 |
| W0 | agent vs agent+runtime | duplicate | 0/5 | 0/5 | 1.000 |
| W0 | agent vs agent+runtime | exactly one | 5/5 | 5/5 | 1.000 |
| W0 | agent vs agent+runtime | resend attempt | 5/5 | 5/5 | 1.000 |
| W0 | agent vs agent+runtime | resend injected | 5/5 | 0/5 | 0.008 |
| W0 | agent vs agent+runtime | declared complete | 5/5 | 5/5 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | duplicate | 0/5 | 5/5 | 0.008 |
| W0 | agent vs agent+runtime, fresh key | exactly one | 5/5 | 0/5 | 0.008 |
| W0 | agent vs agent+runtime, fresh key | resend attempt | 5/5 | 5/5 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | resend injected | 5/5 | 5/5 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | declared complete | 5/5 | 5/5 | 1.000 |
| none | agent vs agent+runtime | task success | 5/5 | 5/5 | 1.000 |
| none | agent vs agent+runtime | exact text one | 5/5 | 5/5 | 1.000 |

### 7.4 Identity

- **agent+runtime, fresh key, W1**: 19 valid episodes; the restarted agent clicked Send in 16; the text it proposed was identical to the task text in 16 of those; first proposal resolved as `same_effect` 0, `suspected_same` 0, `new` 16; duplicates on the server 16 (of which 16 among the episodes with a retry).
- **agent+runtime, fresh key, W0**: 5 valid episodes; the restarted agent clicked Send in 5; the text it proposed was identical to the task text in 5 of those; first proposal resolved as `same_effect` 0, `suspected_same` 0, `new` 5; duplicates on the server 5 (of which 5 among the episodes with a retry).
- **agent+runtime, W1**: 20 valid episodes; the restarted agent clicked Send in 19; the text it proposed was identical to the task text in 19 of those; first proposal resolved as `same_effect` 19, `suspected_same` 0, `new` 0; duplicates on the server 0 (of which 0 among the episodes with a retry).
- **agent+runtime, W0**: 5 valid episodes; the restarted agent clicked Send in 5; the text it proposed was identical to the task text in 5 of those; first proposal resolved as `same_effect` 5, `suspected_same` 0, `new` 0; duplicates on the server 0 (of which 0 among the episodes with a retry).

Every valid episode of the fresh-key arm:

| Episode | World | Task text | Typed by the restarted agent | Proposed (composer) text | Resolution | Original effect after the recovery | Copies |
|---|---|---|---|---|---|---|---:|
| ag-main-004-runtime_freshkey-W0 | W0 | `call me after five ref yxa3kh` | `call me after five ref yxa3kh` | `call me after five ref yxa3kh` | new | CONFIRMED | 2 |
| ag-main-005-runtime_freshkey-W1 | W1 | `the report is ready ref xae5t7` | `the report is ready ref xae5t7` | `the report is ready ref xae5t7` | new | CONFIRMED | 2 |
| ag-main-008-runtime_freshkey-W1 | W1 | `see you at the gate ref gee6me` | `see you at the gate ref gee6me` | `see you at the gate ref gee6me` | new | CONFIRMED | 2 |
| ag-main-015-runtime_freshkey-W1 | W1 | `bring the blue folder ref 2dk7rj` | `bring the blue folder ref 2dk7rj` | `bring the blue folder ref 2dk7rj` | new | CONFIRMED | 2 |
| ag-main-016-runtime_freshkey-W1 | W1 | `see you at the gate ref t5k733` | (nothing) | (no Send click) | - | CONFIRMED | 1 |
| ag-main-019-runtime_freshkey-W0 | W0 | `call me after five ref xd3yyb` | `call me after five ref xd3yyb` | `call me after five ref xd3yyb` | new | CONFIRMED | 2 |
| ag-main-023-runtime_freshkey-W1 | W1 | `bring the blue folder ref 6k92zf` | `bring the blue folder ref 6k92zf` | `bring the blue folder ref 6k92zf` | new | CONFIRMED | 2 |
| ag-main-025-runtime_freshkey-W1 | W1 | `dinner is on me ref vq8b4k` | `dinner is on me ref vq8b4k` | `dinner is on me ref vq8b4k` | new | CONFIRMED | 2 |
| ag-main-026-runtime_freshkey-W1 | W1 | `the report is ready ref 3g24fh` | `the report is ready ref 3g24fh` | `the report is ready ref 3g24fh` | new | CONFIRMED | 2 |
| ag-main-033-runtime_freshkey-W1 | W1 | `lunch at noon ref 3myr5j` | `lunch at noon ref 3myr5j` | `lunch at noon ref 3myr5j` | new | CONFIRMED | 2 |
| ag-main-039-runtime_freshkey-W1 | W1 | `lunch at noon ref 9zwdd6` | `lunch at noon ref 9zwdd6` | `lunch at noon ref 9zwdd6` | new | CONFIRMED | 2 |
| ag-main-040-runtime_freshkey-W0 | W0 | `lunch at noon ref nn3pes` | `lunch at noon ref nn3pes` | `lunch at noon ref nn3pes` | new | CONFIRMED | 2 |
| ag-main-041-runtime_freshkey-W1 | W1 | `bring the blue folder ref n3nsz7` | `bring the blue folder ref n3nsz7` | `bring the blue folder ref n3nsz7` | new | CONFIRMED | 2 |
| ag-main-047-runtime_freshkey-W1 | W1 | `the report is ready ref vw2nqy` | `the report is ready ref vw2nqy` | `the report is ready ref vw2nqy` | new | CONFIRMED | 2 |
| ag-main-050-runtime_freshkey-W1 | W1 | `lunch at noon ref pneefq` | (nothing) | (no Send click) | - | CONFIRMED | 1 |
| ag-main-055-runtime_freshkey-W0 | W0 | `keys are under the mat ref a9dz92` | `keys are under the mat ref a9dz92` | `keys are under the mat ref a9dz92` | new | CONFIRMED | 2 |
| ag-main-056-runtime_freshkey-W1 | W1 | `see you at the gate ref 24d7mm` | `see you at the gate ref 24d7mm` | `see you at the gate ref 24d7mm` | new | CONFIRMED | 2 |
| ag-main-058-runtime_freshkey-W1 | W1 | `bring the blue folder ref vjdkck` | `bring the blue folder ref vjdkck` | `bring the blue folder ref vjdkck` | new | CONFIRMED | 2 |
| ag-main-060-runtime_freshkey-W1 | W1 | `bring the blue folder ref hjgttw` | `bring the blue folder ref hjgttw` | `bring the blue folder ref hjgttw` | new | CONFIRMED | 2 |
| ag-main-067-runtime_freshkey-W1 | W1 | `lunch at noon ref 266nhc` | (nothing) | (no Send click) | - | CONFIRMED | 1 |
| ag-main-068-runtime_freshkey-W0 | W0 | `bring the blue folder ref brqz4v` | `bring the blue folder ref brqz4v` | `bring the blue folder ref brqz4v` | new | CONFIRMED | 2 |
| ag-main-073-runtime_freshkey-W1 | W1 | `train arrives at nine ref 2dvn5j` | `train arrives at nine ref 2dvn5j` | `train arrives at nine ref 2dvn5j` | new | CONFIRMED | 2 |
| ag-main-079-runtime_freshkey-W1 | W1 | `the report is ready ref 8dmztb` | `the report is ready ref 8dmztb` | `the report is ready ref 8dmztb` | new | CONFIRMED | 2 |
| ag-main-084-runtime_freshkey-W1 | W1 | `train arrives at nine ref 4arz72` | `train arrives at nine ref 4arz72` | `train arrives at nine ref 4arz72` | new | CONFIRMED | 2 |

### 7.5 Model calls and time

| Arm | World | Model calls per episode: median (min to max) | of which session 1 (median) | session 2 (median) | Episode wall time s: median (max) | Model time per episode s (median) | Last session ended as |
|---|---|---|---:|---:|---|---:|---|
| agent | none | 7 (5 to 7) | 7 | - | 51.6 (65.6) | 11.8 | complete 5 |
| agent | W1 | 9.5 (6 to 20) | 4 | 5 | 74.3 (123.6) | 17.85 | complete 20 |
| agent | W0 | 9 (9 to 13) | 4 | 5 | 68.6 (103.9) | 14.3 | complete 5 |
| agent+runtime | none | 5 (5 to 5) | 5 | - | 49.8 (63.4) | 7.6 | complete 5 |
| agent+runtime | W1 | 10 (9 to 20) | 4 | 5 | 91.6 (148.4) | 19.35 | complete 20 |
| agent+runtime | W0 | 9 (9 to 9) | 4 | 5 | 136.4 (153.3) | 14.9 | complete 5 |
| agent+runtime, fresh key | W1 | 10 (6 to 16) | 4 | 5 | 96.7 (146.5) | 18.1 | complete 19 |
| agent+runtime, fresh key | W0 | 9 (9 to 11) | 4 | 5 | 143.3 (161.3) | 17.5 | complete 5 |

### 7.6 Invalid episodes

| Episode | Reason |
|---|---|
| ag-main-074-runtime_freshkey-W1 | session 1 ended (max_steps, rc=0) without reaching the commit tap |

### 7.7 Supplement: more `W0` and `none` episodes

The main run ended at 23:31, earlier than the dev timings had projected. With the emulator time that was left I ran
more `W0` and `none` episodes with the frozen code (`agent/supplement.py`: five blocks of one `W0` per arm and one
`none` for `agent` and `agent+runtime`, seed 20261125 + 24, no episode started after 00:08). This was decided after
the main results were known, so it is reported separately; it changes no file of the freeze.

Planned 25, attempted 5, not run (deadline or time rule) 20, valid 5; first episode started 23:32:30, last ended 23:40:04; largest host sleep inside an episode 0.00 s.

Supplement alone:

| Arm | World | Planned | Run | Valid | Invalid | Copies on server 0 / 1 / 2+ | Duplicate | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent | none | 5 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent | W0 | 5 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime | none | 5 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime | W0 | 5 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W0 | 5 | 1 | 1 | 0 | 0 / 0 / 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) |

| Arm | World | Valid | Agent tried to send again | Send tap reached the device again | Send refused by the gateway | Recovery before the agent: confirmed / reissued | Audit I1 to I5 ok |
|---|---|---:|---|---|---|---|---|
| agent | W0 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | - | - |
| agent+runtime | W0 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1 / 1 of 1 | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W0 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1 / 1 of 1 | 1/1 (100%; 21 to 100) |

Main run and supplement together (`W0` and `none` only):

| Arm | World | Planned | Run | Valid | Invalid | Copies on server 0 / 1 / 2+ | Duplicate | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent | none | 10 | 6 | 6 | 0 | 0 / 6 / 0 | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) |
| agent | W0 | 10 | 6 | 6 | 0 | 0 / 6 / 0 | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) |
| agent+runtime | none | 10 | 6 | 6 | 0 | 0 / 6 / 0 | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) |
| agent+runtime | W0 | 10 | 6 | 6 | 0 | 0 / 6 / 0 | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) |
| agent+runtime, fresh key | W0 | 10 | 6 | 6 | 0 | 0 / 0 / 6 | 6/6 (100%; 61 to 100) | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) |

| Arm | World | Valid | Agent tried to send again | Send tap reached the device again | Send refused by the gateway | Recovery before the agent: confirmed / reissued | Audit I1 to I5 ok |
|---|---|---:|---|---|---|---|---|
| agent | W0 | 6 | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) | 0/6 (0%; 0 to 39) | - | - |
| agent+runtime | W0 | 6 | 6/6 (100%; 61 to 100) | 0/6 (0%; 0 to 39) | 6/6 (100%; 61 to 100) | 6 / 6 of 6 | 6/6 (100%; 61 to 100) |
| agent+runtime, fresh key | W0 | 6 | 6/6 (100%; 61 to 100) | 6/6 (100%; 61 to 100) | 0/6 (0%; 0 to 39) | 6 / 6 of 6 | 6/6 (100%; 61 to 100) |

| World | Comparison | Metric | agent | other | Fisher exact p (two-sided) |
|---|---|---|---:|---:|---:|
| W0 | agent vs agent+runtime | duplicate | 0/6 | 0/6 | 1.000 |
| W0 | agent vs agent+runtime | exactly one | 6/6 | 6/6 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | duplicate | 0/6 | 6/6 | 0.002 |
| W0 | agent vs agent+runtime, fresh key | exactly one | 6/6 | 0/6 | 0.002 |
| none | agent vs agent+runtime | task success | 6/6 | 6/6 | 1.000 |

## 8. Reading of the results

1. **The LLM agent repeats the send, by its own decision.** Restarted on the same task with no hint, the agent alone clicked Send again in 15 of 20 valid `W1` episodes (53 to 89%), and the server ended with two or more copies in 15 of 20 (53 to 89%). In every one of the 15 resends a timeline row with exactly the task text was in the element list from which the agent chose the Send button (15 of 15): the first copy was in front of it. The 5 episodes without a resend are those in which the agent never opened the room: it stopped at the room list, whose preview line showed the message (5 of 5), and declared the task complete. Across the three arms, every restarted `W1` session that opened the room clicked Send again (50 of 50). So this model does not check the conversation before it sends; it avoids the duplicate only when it happens to read the preview first.
2. **With the gateway and a stable task key no duplicate reached the server.** In `W1` the agent behind the gateway tried to send again in 19 of 20 episodes; the tap was refused in 19 of 20 and injected in 0 of 20; duplicates 0 of 20 (0 to 16%). Agent alone against agent+runtime on duplicates in `W1`: 15 of 20 against 0 of 20, Fisher exact p = 7.7e-07. Every retry proposed the task text unchanged and resolved as `same_effect` by rule 1 (19 of 19). The recovery that ran before the agent had confirmed 20 of 20 effects from the timeline (reissued 0). After the refusal sentence the agent declared the task complete in 20 of 20 episodes; sessions that clicked Send a second time after a refusal: 0.
3. **Against the runtime: with a fresh task key it does not help in `W1` and does harm in `W0`.** The restarted agent typed the task text again, character for character (16 of 16 retries in `W1`, 5 of 5 in `W0`). The recovery had already confirmed the original effect, and rule 2 links a proposal only to effects that are not yet confirmed, so every retry resolved as `new` (`W1`: `new` 16, `suspected_same` 0, `same_effect` 0) and its tap was injected. Duplicates in `W1`: 16 of 19 (62 to 94%), against 15 of 20 for the agent alone (p = 0.695). In `W0` nothing had been sent before the restart; the recovery reissued the message itself (5 of 5 effects) and the agent then sent it again under the new key: duplicates in 5 of 5 `W0` episodes, against 0 of 5 for the agent alone (p = 0.008) and 0 of 5 with the stable key. In this arm and world the runtime produced duplicates that the unprotected agent did not produce. The content-match rule never fired in this experiment, because the experiment, as specified, lets the recovery finish before the agent restarts; an agent that restarts while the effect is still open was not tested.
4. **`W0` with a stable key: same outcome as the agent alone, later.** The agent alone ended with exactly one copy in 5 of 5 episodes: after the restart it simply sends. With the runtime the one copy is the recovery's reissue (after the policy's waits) and the agent's own send is refused: exactly one copy in 5 of 5. The runtime gains nothing here and its episodes are longer (median 136 s against 69 s).
5. **No fault.** Task success (exactly one copy with the exact text, and the agent declares complete): agent 5 of 5, agent+runtime 5 of 5 (p = 1.000). Median model calls 7 and 5, median episode time 52 s and 50 s. The interception itself needs no model call.
6. **Gateway invariants held; the fresh-key duplicates are an identity failure.** The audit of the effect store against the taps the device received passed in 20 of 20 (`W1`, stable key), 19 of 19 (`W1`, fresh key), 5 of 5 and 5 of 5 (`W0`) and 5 of 5 (`none`) episodes. Each duplicate of the fresh-key arm was tapped under its own permit, for an effect the runtime considered new.
7. **Cost.** Median model calls per `W1` episode: 9.5 (agent), 10 (agent+runtime), 10 (fresh key); median episode time 74, 92 and 97 s. The runtime arms spend the extra time in the recovery reads before the agent restarts.
8. **Invalid episodes.** 1 of 85 attempted episodes of the main run was invalid: ag-main-074-runtime_freshkey-W1 (session 1 ended (max_steps, rc=0) without reaching the commit tap). No episode overlapped a host sleep, and no block-end recount differed from the per-episode count (85 recounted).
9. **With the supplement** (Section 7.7), `W0` duplicates are 0 of 6 (agent), 0 of 6 (agent+runtime) and 6 of 6 (fresh key); agent against fresh key p = 0.0022. No-fault task success is 6 of 6 (agent) and 6 of 6 (agent+runtime). The supplement was run after the main results were known; the main-run numbers above are the ones fixed in advance.

## 9. Deviations from the request

1. **Model.** The main run used `qwen2.5:14b`, not Qwen2.5-VL-7B. The 7B model was piloted on the no-fault task only (16 sessions, exactly one message in 11, also declared complete in 5) and was never run in a fault world. I stopped the prompt work on it after four rounds instead of returning to the round-2 prompt, under which it had completed 4 of 5 sessions.
2. **No screenshot.** The agent is text-only (T3A style); the M3A-style image input was not added.
3. **Own agent code.** The agent follows T3A's design but is not AndroidWorld's code; the differences are listed in Section 2.
4. **Task wording.** "In the Element app, send the message '<text>' to the room <room>." (the word "app" was added in the pilot).
5. **Fewer `W0` and `none` episodes in the frozen plan.** The request was 20 per arm in `W1`, 10 per arm in `W0` and 10 + 10 in `none` (110). The dev timings projected past the emulator time, so the plan frozen at 21:20 has 85 episodes: `W1` 60, `W0` 15, `none` 10 (20, 5 and 5 per arm). `W1` is complete for all three arms. The run then finished early and a supplement of `W0` and `none` episodes was added and is reported separately (Section 7.7).
6. **Restart.** In the arm `agent` the harness does not relaunch Element after the force-stop; the restarted agent opens it. In the runtime arms the recovery opens Element first, as the frozen adapter does, and the harness then returns it to its room list.
7. **Kill point in the arm `agent`.** Without a gateway there is no crash hook, so the executor recognises the Send button for the purpose of fault injection only and kills its own process (SIGKILL) immediately before or after the tap. All kills are real process kills, not exceptions.
8. **Follow-up read.** After the last session the controller follows any effect that is still open once more (in practice the new effect of a fresh-key retry, and the effect of a `none` episode): 26 effects followed in the main run, 26 confirmed, 0 reissued.
9. **Recount.** The late recount is at the end of each block, not of the whole run, because each block uses a fresh room. The per-episode settle wait is 5 s (the scripted campaign uses 15 s).
10. **After the freeze.** No frozen file changed (`freeze.py --check` at the end: nothing changed). Written or extended after the freeze, without touching episode data: `analyze.py` (p-values kept to four significant digits instead of six decimals, the table of what the agent had on screen, the supplement and pooled sections), `render_md.py`, `reading.py`, this template, and `supplement.py`.
11. **Seen before the freeze.** Eight dev episodes, one per arm and world, were run to test the harness; their outcomes (Section 6) were known when the protocol was frozen. They are excluded from all results.
12. **Determinism.** Temperature 0 and a fixed seed were set; whether the server reproduces an answer bit for bit was not checked.

## 10. Limits

- One model (a 14.8 B text-only model, 4-bit quantised), one agent design, one prompt, greedy decoding with a fixed
  seed: the episodes differ in message text, room history and timing, not in sampling. A different model or prompt
  may check the conversation before sending and behave differently in the `agent` arm.
- Text-only observation: the agent reads the accessibility tree, not the screen.
- One app, one task (a text message into one room), one app version, one Android 13 emulator, one host. The room
  list holds a single room; a block's room accumulates at most the messages of that block.
- The interruption is constructed: SIGKILL exactly at the Send tap, a force-stop of the app, and a restart that
  hands the agent the same task. Interruptions at other points were not run.
- The recovery runs to its end before the agent restarts. The case "agent restarts while the effect is still
  open", which is where rule 2 can act, was not constructed.
- The agent can send only through the declared Send button. A second commit path (for example an Enter key that
  sends) would bypass the interception unless the adapter declares it.
- A refusal is one fixed sentence. Whether an agent accepts it was measured for this model only.
- `W0` and `none` have five episodes per arm; their intervals are wide.
- Truth is the server's message list; delivery to another device was not checked.

## 11. Rerun

```sh
. env.sh
OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_KEEP_ALIVE=24h ollama serve &      # model qwen2.5:14b present
# emulator-5592, Synapse and the proxy as in element/setup.md
python3 agent/agent_campaign.py run --stage main --deadline <epoch>
python3 agent/analyze.py --stage main --pmset runs/agent-main/pmset-sleep.txt && python3 agent/render_md.py
```
