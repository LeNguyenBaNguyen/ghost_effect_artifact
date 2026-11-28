#!/bin/zsh
# Element rig, after the scripted Element stages: the pilot of stage agent-models, then the stage with every model
# that completed the no-fault task at least once in its two pilot episodes (rule of runs/LOOP1-PLAN.md).
cd "${0:A:h}"; . ./env.sh
while pgrep -f "chain_el.sh" >/dev/null; do sleep 15; done
python3 agent/models_campaign.py run --stage dev > logs/am-dev.log 2>&1
KEEP=$(python3 - <<'P'
import json
ok = {}
for l in open("runs/agent-models-dev/episodes.jsonl"):
    r = json.loads(l)
    ok.setdefault(r["model"], 0)
    if r.get("valid") and (r.get("graded") or {}).get("task_success"):
        ok[r["model"]] += 1
print(",".join(m for m, k in ok.items() if k >= 1))
P
)
echo "$(date) pilot done; models kept: $KEEP" >> logs/am-dev.log
[ -n "$KEEP" ] && python3 agent/models_campaign.py run --stage main --models "$KEEP" --deadline $(date -j -f "%Y-%m-%d %H:%M" "2026-11-27 19:30" +%s) > logs/am-main.log 2>&1
echo "=== $(date) agent chain done" >> logs/am-main.log
