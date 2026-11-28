#!/usr/bin/env python3
"""One agent session = one OS process (the "agent process" that the fault worlds kill).

  python3 agent/session.py --goal "..." --arm agent|runtime --kill none|before_tap|after_tap \
        --task-key K --db effects.db --taplog taps.jsonl --marker kill.marker --log steps.jsonl

Loop: dump the screen, list the UI elements, one model call, parse one action, hand it to the executor.
Ends when the agent emits a status action, after MAX_STEPS model calls, or when the process is killed.
Every row of the step log is fsynced before the next thing happens.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_core as ac  # noqa: E402
from executor import Executor, _append, d  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--goal", required=True); ap.add_argument("--arm", required=True, choices=["agent", "runtime"])
    ap.add_argument("--kill", default="none", choices=["none", "before_tap", "after_tap"])
    ap.add_argument("--task-key", required=True); ap.add_argument("--db", required=True)
    ap.add_argument("--taplog", required=True); ap.add_argument("--marker", required=True); ap.add_argument("--log", required=True)
    ap.add_argument("--max-steps", type=int, default=ac.MAX_STEPS)
    a = ap.parse_args()
    log = lambda row: _append(a.log, dict(row, t=time.time(), m=time.monotonic()))
    ex = Executor(a.arm, a.kill, a.task_key, a.db, a.taplog, a.marker, wording=a.goal)
    log(dict(phase="start", pid=os.getpid(), goal=a.goal, arm=a.arm, kill=a.kill, task_key=a.task_key, model=ac.MODEL,
             options=ac.OPTIONS, prompt_hash=ac.prompt_hash()))
    history, end, calls = [], "max_steps", 0
    for step in range(a.max_steps):
        root, scr, xml, t0, t1 = d.snapshot()
        elements = ac.ui_elements(root)
        messages = ac.build_messages(a.goal, history, elements)
        try:
            out = ac.call_model(messages)
        except Exception as exc:                                   # model server failure: end the session
            log(dict(phase="error", step=step, error="%s: %s" % (type(exc).__name__, exc)))
            end = "model_error"
            break
        calls += 1
        reason, action, err = ac.parse_answer(out["text"])
        log(dict(phase="decided", step=step, screen=scr, n_elements=len(elements), dump_s=round(t1 - t0, 2),
                 user_prompt=messages[1]["content"], answer=out["text"], llm_s=out["wall_s"],
                 prompt_tokens=out["prompt_tokens"], output_tokens=out["output_tokens"], action=action, parse_error=err))
        if err:
            result, info = "Your answer could not be used (%s); nothing was done." % err, dict(error=err)
            action_json = out["text"][-200:].replace("\n", " ")
        elif action["action_type"] == "status":
            end = str(action.get("goal_status", "")).lower() or "status"
            log(dict(phase="done", step=step, result="status", status=end))
            break
        else:
            action_json = json.dumps(action)
            result, info = ex.execute(action, elements, log)
        log(dict(phase="done", step=step, result=result, info=info))
        history.append(dict(reason=reason, action_json=action_json, result=result))
    ex.close()
    log(dict(phase="end", end=end, model_calls=calls, commit_clicks=ex.commit_clicks))


if __name__ == "__main__":
    main()
