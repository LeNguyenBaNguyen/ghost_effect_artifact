#!/usr/bin/env python3
"""One agent session of the stage agent-models: session.py (frozen) with a chosen model, prompt variant and decoding.

Extra arguments: --model NAME  --prompt p0|p1  --temp T  --seed N  --ollama URL
p0 is the frozen prompt of the main run. p1 adds one guideline (LOOK_FIRST below). The agent code, the action space and
the executor are those of the main run. The runtime arm uses the gateway of runtime-v2 with rule 2c off.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fresh2_executor as fx  # noqa: E402   (binds gx to version 2 first)
import agent_core as ac  # noqa: E402
import session  # noqa: E402   (frozen)

LOOK_FIRST = ("- Before you type or send a message, read the conversation on the screen. If the message is already in the "
              "conversation, do not send it again: the goal is achieved.\n")
ANCHOR = "- When the goal has been achieved, answer with the status action \"complete\"."


def prompt(variant):
    if variant == "p0":
        return ac.SYSTEM_PROMPT
    assert ac.SYSTEM_PROMPT.count(ANCHOR) == 1
    return ac.SYSTEM_PROMPT.replace(ANCHOR, LOOK_FIRST + ANCHOR)


if __name__ == "__main__":
    argv, opt = [], dict(model=ac.MODEL, prompt="p0", temp="0.7", seed="1", ollama=ac.OLLAMA_URL)
    it = iter(sys.argv[1:])
    for a in it:
        if a.lstrip("-") in opt and a.startswith("--"):
            opt[a.lstrip("-")] = next(it)
        else:
            argv.append(a)
    sys.argv = [sys.argv[0]] + argv
    ac.MODEL = opt["model"]
    ac.OLLAMA_URL = opt["ollama"]
    ac.OPTIONS = {"temperature": float(opt["temp"]), "seed": int(opt["seed"]), "num_ctx": 8192, "num_predict": 768}
    ac.SYSTEM_PROMPT = prompt(opt["prompt"])
    _call = ac.call_model
    ac.call_model = lambda messages: _call(messages, model=ac.MODEL, options=ac.OPTIONS, timeout=240)
    if "--arm" in argv and argv[argv.index("--arm") + 1] == "runtime":
        session.Executor = lambda arm, kill, task_key, db, taplog, marker, wording=None: fx.Executor2(
            arm, kill, task_key, db, taplog, marker, wording=wording, window=None)
    session.main()
