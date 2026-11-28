#!/bin/zsh
# Addendum 3 (27 Nov): after the calendar workers end -> e0-device-v2 on the four rigs; after agent-models ends -> agent-cal
# (schedule mainr) with qwen2.5:14b and the best model by the rule of Addendum 2; stop all new episodes at 21:45.
cd "${0:A:h}"; . ./env.sh
STOPAT=$(date -j -f "%Y-%m-%d %H:%M" "2026-11-27 21:45" +%s)
log=logs/chain_late.log
echo "$(date) chain_late started" >> $log
while pgrep -f "worker4.sh" >/dev/null; do sleep 20; done
echo "$(date) calendar workers ended" >> $log
if [ $(date +%s) -lt $STOPAT ]; then
  i=0; for r in A C D E; do python3 calendar/e0_device_v2.py --rig $r --part $i --parts 4 --reps 2 > logs/e0v2-$r.log 2>&1 & i=$((i+1)); done; wait
  echo "$(date) e0-device-v2 ended" >> $log
fi
while pgrep -f "models_campaign.py run" >/dev/null; do sleep 20; done
echo "$(date) agent-models ended" >> $log
BEST=$(python3 - <<'P'
import json
sc = {}
for l in open("runs/agent-models/episodes.jsonl"):
    r = json.loads(l)
    if not r.get("valid") or r["model"].startswith("qwen2.5:14b"): continue
    if r["arm"] == "agent" and r["prompt"] == "p0" and r["world"] in ("none", "W1"):
        s = sc.setdefault(r["model"], [0, 0]); s[1] += 1; s[0] += int(bool((r.get("graded") or {}).get("task_success")))
best = max(sc, key=lambda m: (sc[m][0] / max(sc[m][1], 1), sc[m][1]))
print(best)
json.dump({"scores": sc, "chosen": best}, open("runs/agent-cal-MODEL-CHOICE.json", "w"), indent=1)
P
)
echo "$(date) agent-cal models: qwen2.5:14b-instruct-q4_K_M,$BEST" >> $log
( while [ $(date +%s) -lt $STOPAT ]; do sleep 20; done; touch runs/STOP-AC; echo "$(date) STOP-AC by time rule" >> $log ) &
for r in A C D E; do ./worker_ac.sh $r "qwen2.5:14b-instruct-q4_K_M,$BEST" mainr & done; wait
echo "$(date) agent-cal ended" >> $log
