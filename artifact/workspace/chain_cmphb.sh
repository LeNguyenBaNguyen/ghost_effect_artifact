#!/bin/zsh
# Addendum 4: stage cmphb on the four calendar rigs after twin (or after a failed/skipped twin); stop at 21:45.
cd "${0:A:h}"; . ./env.sh
log=logs/chain_late.log
setopt nonomatch
while true; do
  nt=$(cat runs/twin/episodes-*.jsonl 2>/dev/null | wc -l | tr -d ' ')
  if grep -q "both valid: 0\|twin not run" $log; then break; fi
  if [ "$nt" -ge 20 ] && ! pgrep -f "worker4.sh . twin" >/dev/null; then break; fi
  sleep 20
done
echo "$(date) cmphb starts" >> $log
mkdir -p runs/cmphb; touch runs/cmphb/READY
( stopat=$(date -j -f "%Y-%m-%d %H:%M" "2026-11-27 21:45" +%s); while [ $(date +%s) -lt $stopat ]; do sleep 20; done; touch runs/STOP4 ) &
for r in A C D E; do ./worker4.sh $r cmphb & done
while pgrep -f "worker4.sh . cmphb" >/dev/null; do sleep 20; done
echo "$(date) cmphb ended" >> $log
