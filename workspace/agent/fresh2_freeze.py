#!/usr/bin/env python3
"""Write agent/FROZEN-fresh2.json for the stage agent-fresh2 (FROZEN.json of the main run is not touched).
  python3 agent/fresh2_freeze.py            write (refuses to overwrite)
  python3 agent/fresh2_freeze.py --check    compare the current files with the frozen hashes (both freezes)"""
import hashlib, json, sys, time, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(HERE))
import fresh2_campaign as c2
import fresh2_executor as fx
import agent_core as ac

MAIN = json.load(open(HERE / "FROZEN.json"))
FILES = sorted(set(list(MAIN["files_sha256"]) + ["agent/fresh2_executor.py", "agent/fresh2_session.py", "agent/fresh2_campaign.py"]
                   + ["runtime-v2/gx/" + p.name for p in (W / "runtime-v2" / "gx").glob("*.py")]))
sha = lambda f: hashlib.sha256((W / f).read_bytes()).hexdigest()

if "--check" in sys.argv:
    fz = json.load(open(HERE / "FROZEN-fresh2.json"))
    now = {f: sha(f) for f in FILES}
    diff = {f: (fz["files_sha256"].get(f), now[f]) for f in now if fz["files_sha256"].get(f) != now[f]}
    diff_main = {f: h for f, h in MAIN["files_sha256"].items() if sha(f) != h}
    print("changed since the fresh2 freeze:", diff or "nothing", "| changed since the main freeze:", diff_main or "nothing")
    sys.exit(1 if diff or diff_main else 0)
if (HERE / "FROZEN-fresh2.json").exists():
    sys.exit("FROZEN-fresh2.json exists; not overwriting")
assert all(sha(f) == h for f, h in MAIN["files_sha256"].items()), "a file of the main freeze changed"
tags = json.loads(urllib.request.urlopen(ac.OLLAMA_URL + "/api/tags").read())
model = [m for m in tags["models"] if m["name"] == ac.MODEL][0]
sched = c2.schedule("main")
count = {}
for e in sched:
    count["%s|%s" % (e["arm"], e["world"])] = count.get("%s|%s" % (e["arm"], e["world"]), 0) + 1
frozen = dict(
    frozen_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), stage="agent-fresh2",
    unchanged_from_main_freeze="agent, model, decoding, prompts, task wording, fault recipe and scoring: agent/FROZEN.json (all its file hashes verified at this freeze)",
    model=dict(name=ac.MODEL, ollama_digest=model["digest"], options=ac.OPTIONS, prompt_sha256=ac.prompt_hash()),
    runtime="runtime-v2 (gx version 2), bound by agent/fresh2_executor.py before the frozen modules are imported",
    window=dict(rule2_confirmed_window_s=fx.WINDOW_S,
                why="longer than recovery plus a restarted session: about six times the longest restart-to-Send-click time of the main run (101 s)",
                off_in="repeat_off (window None)"),
    refusal_wording=fx.REFUSAL, task_wording=c2.TASK, task_again=c2.TASK_AGAIN,
    arms={"runtimev2_freshkey|W1,W0": "fresh task key after the restart, rule 2c on; recovery first, then the agent",
          "runtimev2|W1,W0": "stable task key, rule 2c on",
          "repeat_on|none": "task 1 sends T and completes, follow-up confirms it, then a new task with a new key asks for T again; rule 2c on. Valid only if task 1 ended with exactly one confirmed copy and status complete",
          "repeat_off|none": "the same with rule 2c off (v2 gateway, window None)",
          "freshkey_open|W1": "fresh key; the agent is restarted right after the fault, the recovery runs after session 2; rule 2c on"},
    scoring_additions="first refusal kind per episode (confirmed_recently = rule 2c, suspected_same = rule 2 on an open effect, confirmed = rule 1); "
                      "wanted repeat: copies 0/1/2, declared complete, declared complete with one copy; audit with gx.audit of runtime-v2",
    plan=dict(blocks=c2.BLOCKS, per_block="2 fresh W1, 1 fresh W0, 1 stable W1, 1 repeat_on, 1 open W1, plus stable W0 (even blocks) or repeat_off (odd blocks); shuffled within the block; fresh room per block",
              episodes=len(sched), per_cell=count, seed="20261125 + 32",
              order_sha256=hashlib.sha256("\n".join(e["id"] for e in sched).encode()).hexdigest(),
              time_rule="no episode starts after --deadline; at a block boundary, while the projected end passes the deadline, the lowest "
                        "priority is dropped from the remaining blocks: first freshkey_open, then the repeat arms, then the stable-key arms; "
                        "the fresh-key cells are never dropped"),
    files_sha256={f: sha(f) for f in FILES})
json.dump(frozen, open(HERE / "FROZEN-fresh2.json", "w"), indent=1)
print("frozen", frozen["frozen_at"], len(FILES), "files", count)
