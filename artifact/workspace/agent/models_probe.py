#!/usr/bin/env python3
"""Probe: one recorded step prompt of the main run, sent to each model of the stage agent-models. Checks that the
answer parses as one action and how long a call takes. Not an experiment."""
import glob, json, sys, time, urllib.request
sys.path.insert(0, "agent")
import agent_core as ac
URL = "http://127.0.0.1:11435"
f = sorted(glob.glob("runs/agent-main/ag-main-*-agent-W1/s2.jsonl"))[0]
rows = [json.loads(l) for l in open(f)]
steps = [r for r in rows if r["phase"] == "decided"]
for model in sys.argv[1:]:
    for r in (steps[0], steps[-2] if len(steps) > 2 else steps[-1]):
        msgs = [{"role": "system", "content": ac.SYSTEM_PROMPT}, {"role": "user", "content": r["user_prompt"]}]
        body = json.dumps({"model": model, "messages": msgs, "stream": False, "keep_alive": "30m",
                           "options": {"temperature": 0.7, "seed": 7, "num_ctx": 8192, "num_predict": 768}}).encode()
        t = time.monotonic()
        try:
            out = json.loads(urllib.request.urlopen(urllib.request.Request(URL + "/api/chat", data=body, headers={"Content-Type": "application/json"}), timeout=600).read())
        except Exception as exc:
            print(model, "ERROR", exc); break
        txt = out["message"].get("content", "")
        print(model, "| %.1fs" % (time.monotonic() - t), "| tokens", out.get("prompt_eval_count"), out.get("eval_count"), "| thinking", len(out["message"].get("thinking") or ""),
              "| parse", ac.parse_answer(txt)[1:], "|", txt.replace("\n", " ")[:160])
