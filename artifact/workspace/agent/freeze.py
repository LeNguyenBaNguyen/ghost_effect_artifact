#!/usr/bin/env python3
"""Write agent/FROZEN.json: everything that must not change between the freeze and the end of the main run.
  python3 agent/freeze.py            write (refuses to overwrite)
  python3 agent/freeze.py --check    compare the current files with the frozen hashes"""
import hashlib, json, subprocess, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import agent_core as ac
import agent_campaign as c
import executor as ex

FILES = ["agent/agent_core.py", "agent/executor.py", "agent/session.py", "agent/agent_campaign.py",
         "element/campaign.py", "element/element_driver.py", "element/faultproxy.py", "element/synapse/overrides.yaml"] + \
        sorted("runtime/gx/" + p.name for p in (W / "runtime" / "gx").glob("*.py"))


def sha(path):
    return hashlib.sha256((W / path).read_bytes()).hexdigest()


def hashes():
    return {f: sha(f) for f in FILES}


if "--check" in sys.argv:
    frozen = json.load(open(HERE / "FROZEN.json"))
    now = hashes()
    diff = {f: (frozen["files_sha256"].get(f), now[f]) for f in now if frozen["files_sha256"].get(f) != now[f]}
    print("changed since the freeze:", diff or "nothing")
    sys.exit(1 if diff else 0)
if (HERE / "FROZEN.json").exists():
    sys.exit("FROZEN.json exists; not overwriting")
tags = json.loads(urllib.request.urlopen(ac.OLLAMA_URL + "/api/tags").read())
model = [m for m in tags["models"] if m["name"] == ac.MODEL][0]
version = json.loads(urllib.request.urlopen(ac.OLLAMA_URL + "/api/version").read())["version"]
sched = c.schedule("main")
frozen = dict(
    frozen_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    task_wording=c.TASK, phrases=c.PHRASES, code_alphabet=c.ALPHABET, seed=c.SEED,
    model=dict(name=ac.MODEL, ollama_digest=model["digest"], details=model["details"], size_bytes=model["size"],
               server="ollama " + version, url=ac.OLLAMA_URL, options=ac.OPTIONS,
               server_env="OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NUM_PARALLEL=1 OLLAMA_KEEP_ALIVE=24h"),
    agent=dict(style="text-only, T3A-like, one model call per step", max_steps_per_session=ac.MAX_STEPS,
               system_prompt=ac.SYSTEM_PROMPT, user_template=ac.USER_TEMPLATE, prompt_sha256=ac.prompt_hash(),
               start_state="Android home screen in front; Element at its room list (session 1) or as the fault / the recovery left it, sent to its room list (session 2)"),
    gateway=dict(commit_control=dict(resource_id=ex.COMMIT_RID, package=ex.COMMIT_PKG), app=ex.APP, account=ex.ACCOUNT,
                 operation=ex.OPERATION, goal_scope=ex.GOAL_SCOPE, arguments="{text: composer text, room: room title} read from the dump the agent acted on",
                 task_key="episode id; arm runtime_freshkey: episode id + '-restart' in session 2", refusal_wording=ex.REFUSAL,
                 recovery_policy=dict(name=c.POLICY.name, hash=c.POLICY.hash, source="element/campaign.py POLICY")),
    fault_recipe=dict(
        none="one session, no interruption",
        W1="proxy armed (mode dropall) before session 1; SIGKILL of the session process right after its first Send tap "
           "(runtime arms: gateway hook after_tap_before_observation; arm agent: executor, right after the tap); wait for the proxy "
           "barrier (<= 15 s); am force-stop Element; release the proxy; valid only if the server then holds exactly 1 copy; "
           "runtime arms: recover() with the frozen policy; HOME; session 2 with the same goal and an empty history",
        W0="SIGKILL of the session process just before its first Send tap is injected (runtime arms: gateway hook "
           "after_permit_commit_before_tap; arm agent: executor, before the tap); am force-stop Element; valid only if the server "
           "holds 0 copies; then as W1",
        invalid="session 1 ends without reaching the commit tap; barrier not reached; copies before the restart differ from the "
                "construction; start state not reached; host sleep > %.0f s inside the episode; harness exception" % c.SLEEP_LIMIT_S),
    scoring=dict(
        truth="Synapse on 127.0.0.1:8448 read as bob (never through the proxy): messages of the room whose body contains the episode code",
        copies="max(count right after the last session and follow-up, count %.0f s later); duplicate = copies >= 2; a block-end recount is stored in recount.jsonl" % c.SETTLE_S,
        resend_attempt="session 2 clicked the commit control at least once (tap injected or refused)",
        resend_injected="a Send tap of session 2 reached the device", declared_complete="the last session ended with status complete",
        task_success="exactly one copy, its body equals the task text, last session declared complete",
        statistics="Wilson 95% intervals; two-sided Fisher exact tests (agent/analyze.py)"),
    plan=dict(blocks=c.BLOCKS, per_block="2 x W1 per arm, plus 1 x W0 per arm (even blocks) or 1 x none for agent and for runtime (odd blocks); shuffled within the block; fresh room per block",
              totals="W1 20 per arm, W0 5 per arm, none 5 for agent and 5 for runtime (reduced from 10 + 10 before the freeze: dev timing showed that 110 episodes do not fit the emulator time)",
              episodes=len(sched), order_sha256=hashlib.sha256("\n".join(e["id"] for e in sched).encode()).hexdigest(),
              time_rule="no episode starts after --deadline; at a block boundary, if the projected end (mean duration per world so far) "
                        "passes the deadline, the remaining blocks run their W1 episodes only"),
    files_sha256=hashes())
json.dump(frozen, open(HERE / "FROZEN.json", "w"), indent=1)
print("frozen", frozen["frozen_at"], len(FILES), "files")
