#!/usr/bin/env python3
"""Print a session step log compactly. Usage: show.py steps.jsonl"""
import json, sys
for l in open(sys.argv[1]):
    r = json.loads(l)
    if r["phase"] == "decided":
        print(r["step"], r["screen"], "els", r["n_elements"], "dump", r["dump_s"], "llm", r["llm_s"], "tok", r["prompt_tokens"], r["output_tokens"], "|", r["answer"].replace("\n", " | "))
    elif r["phase"] == "commit":
        print("   commit:", {k: r.get(k) for k in ("composer_text", "room", "resolution", "dispatchable", "effect_status", "task_key")})
    elif r["phase"] in ("done", "end", "error"):
        print("   ->", {k: v for k, v in r.items() if k in ("result", "end", "model_calls", "status", "error", "commit_clicks")})
