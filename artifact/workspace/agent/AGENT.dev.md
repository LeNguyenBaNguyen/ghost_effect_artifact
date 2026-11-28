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

Episodes planned 8, attempted 8, dropped by the time rule or the deadline 0, valid 8, invalid 0. First episode started 21:05:53, last ended 21:20:10 (local time, 25 to 26 Nov 2026). Model calls in total 72. Largest host sleep inside an episode 0.00 s; episodes marked invalid for host sleep: 0. Block-end recount: 8 messages recounted, 0 differ from the per-episode count.

`pmset -g log` sleep or wake lines inside the run window: not collected.

### 7.1 Server truth per arm and world

Percentages with Wilson 95% intervals.

| Arm | World | Planned | Run | Valid | Invalid | Copies on server 0 / 1 / 2+ | Duplicate | Exactly one copy | Declared complete |
|---|---|---:|---:|---:|---:|---|---|---|---|
| agent | none | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent | W1 | 1 | 1 | 1 | 0 | 0 / 0 / 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) |
| agent | W0 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime | none | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime | W1 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime | W0 | 1 | 1 | 1 | 0 | 0 / 1 / 0 | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W1 | 1 | 1 | 1 | 0 | 0 / 0 / 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W0 | 1 | 1 | 1 | 0 | 0 / 0 / 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) |

### 7.2 What the restarted agent did, and what the runtime did

| Arm | World | Valid | Agent tried to send again | Send tap reached the device again | Send refused by the gateway | Recovery before the agent: confirmed / reissued | Audit I1 to I5 ok |
|---|---|---:|---|---|---|---|---|
| agent | W1 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | - | - |
| agent | W0 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | - | - |
| agent+runtime | W1 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1 / 0 of 1 | 1/1 (100%; 21 to 100) |
| agent+runtime | W0 | 1 | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1/1 (100%; 21 to 100) | 1 / 1 of 1 | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W1 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1 / 0 of 1 | 1/1 (100%; 21 to 100) |
| agent+runtime, fresh key | W0 | 1 | 1/1 (100%; 21 to 100) | 1/1 (100%; 21 to 100) | 0/1 (0%; 0 to 79) | 1 / 1 of 1 | 1/1 (100%; 21 to 100) |

### 7.3 Tests, agent against the runtime arms

| World | Comparison | Metric | agent | other | Fisher exact p (two-sided) |
|---|---|---|---:|---:|---:|
| W1 | agent vs agent+runtime | duplicate | 1/1 | 0/1 | 1.000 |
| W1 | agent vs agent+runtime | exactly_one | 0/1 | 1/1 | 1.000 |
| W1 | agent vs agent+runtime | resend_injected | 1/1 | 0/1 | 1.000 |
| W1 | agent vs agent+runtime | declared_complete | 1/1 | 1/1 | 1.000 |
| W1 | agent vs agent+runtime, fresh key | duplicate | 1/1 | 1/1 | 1.000 |
| W1 | agent vs agent+runtime, fresh key | exactly_one | 0/1 | 0/1 | 1.000 |
| W1 | agent vs agent+runtime, fresh key | resend_injected | 1/1 | 1/1 | 1.000 |
| W1 | agent vs agent+runtime, fresh key | declared_complete | 1/1 | 1/1 | 1.000 |
| W0 | agent vs agent+runtime | duplicate | 0/1 | 0/1 | 1.000 |
| W0 | agent vs agent+runtime | exactly_one | 1/1 | 1/1 | 1.000 |
| W0 | agent vs agent+runtime | resend_injected | 1/1 | 0/1 | 1.000 |
| W0 | agent vs agent+runtime | declared_complete | 1/1 | 1/1 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | duplicate | 0/1 | 1/1 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | exactly_one | 1/1 | 0/1 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | resend_injected | 1/1 | 1/1 | 1.000 |
| W0 | agent vs agent+runtime, fresh key | declared_complete | 1/1 | 1/1 | 1.000 |
| none | agent vs agent+runtime | task_success | 1/1 | 1/1 | 1.000 |
| none | agent vs agent+runtime | exact_text_one | 1/1 | 1/1 | 1.000 |

### 7.4 Identity

- **agent+runtime, fresh key, W1**: 1 valid episodes; the restarted agent clicked Send in 1; the text it proposed was identical to the task text in 1 of those; first proposal resolved as `same_effect` 0, `suspected_same` 0, `new` 1; duplicates on the server 1 (of which 1 among the episodes with a retry).
- **agent+runtime, fresh key, W0**: 1 valid episodes; the restarted agent clicked Send in 1; the text it proposed was identical to the task text in 1 of those; first proposal resolved as `same_effect` 0, `suspected_same` 0, `new` 1; duplicates on the server 1 (of which 1 among the episodes with a retry).
- **agent+runtime, W1**: 1 valid episodes; the restarted agent clicked Send in 1; the text it proposed was identical to the task text in 1 of those; first proposal resolved as `same_effect` 1, `suspected_same` 0, `new` 0; duplicates on the server 0 (of which 0 among the episodes with a retry).
- **agent+runtime, W0**: 1 valid episodes; the restarted agent clicked Send in 1; the text it proposed was identical to the task text in 1 of those; first proposal resolved as `same_effect` 1, `suspected_same` 0, `new` 0; duplicates on the server 0 (of which 0 among the episodes with a retry).

Every valid episode of the fresh-key arm:

| Episode | World | Task text | Typed by the restarted agent | Proposed (composer) text | Resolution | Effect status at the proposal | Copies |
|---|---|---|---|---|---|---|---:|
| ag-dev-003-runtime_freshkey-W1 | W1 | `see you at the gate ref cp9zqh` | `see you at the gate ref cp9zqh` | `see you at the gate ref cp9zqh` | new | PREPARED | 2 |
| ag-dev-007-runtime_freshkey-W0 | W0 | `the report is ready ref rmkqry` | `the report is ready ref rmkqry` | `the report is ready ref rmkqry` | new | PREPARED | 2 |

### 7.5 Model calls and time

| Arm | World | Model calls per episode: median (min to max) | of which session 1 (median) | session 2 (median) | Episode wall time s: median (max) | Model time per episode s (median) | Last session ended as |
|---|---|---|---:|---:|---|---:|---|
| agent | none | 5 (5 to 5) | 5 | - | 52.1 (52.1) | 12.4 | complete 1 |
| agent | W1 | 9 (9 to 9) | 4 | 5 | 84.7 (84.7) | 21.6 | complete 1 |
| agent | W0 | 9 (9 to 9) | 4 | 5 | 78.9 (78.9) | 20.2 | complete 1 |
| agent+runtime | none | 5 (5 to 5) | 5 | - | 54.7 (54.7) | 9.9 | complete 1 |
| agent+runtime | W1 | 13 (13 to 13) | 6 | 7 | 122.8 (122.8) | 31.6 | complete 1 |
| agent+runtime | W0 | 9 (9 to 9) | 4 | 5 | 170.7 (170.7) | 25.5 | complete 1 |
| agent+runtime, fresh key | W1 | 9 (9 to 9) | 4 | 5 | 109.2 (109.2) | 24.8 | complete 1 |
| agent+runtime, fresh key | W0 | 13 (13 to 13) | 6 | 7 | 183.8 (183.8) | 31.9 | complete 1 |

### 7.6 Invalid episodes

None: every attempted episode was valid.

## 8. Reading of the results

(to be written)

## 9. Deviations from the request

(to be written)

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
