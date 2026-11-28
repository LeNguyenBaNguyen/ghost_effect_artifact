#!/usr/bin/env python3
"""Pilot tool: replay saved screens (user prompts from step logs) against a model / prompt variant, offline.
Usage: replay.py <model> <variant> file.jsonl:step [...]"""
import json, sys, re
sys.path.insert(0, __file__.rsplit("/", 1)[0])
import agent_core as ac

def variant(user, v):
    if v == "check":
        user = user.replace("Look at the result of your last action and at the current screen, then decide the NEXT action that brings you closer to the goal.",
                            "First check the current screen: is the goal already achieved (for a message: does the message already appear in the conversation)? If yes, the only correct action is the status action \"complete\". If not, decide the NEXT action that brings you closer to the goal.")
    return user

model, v = sys.argv[1], sys.argv[2]
for spec in sys.argv[3:]:
    path, step = spec.rsplit(":", 1)
    rows = [json.loads(l) for l in open(path)]
    dec = [r for r in rows if r["phase"] == "decided" and r["step"] == int(step)][0]
    out = ac.call_model([{"role": "system", "content": ac.SYSTEM_PROMPT}, {"role": "user", "content": variant(dec["user_prompt"], v)}], model=model)
    print(spec.split("/")[-2][-22:], step, out["wall_s"], "|", out["text"].replace("\n", " | ")[:300])
