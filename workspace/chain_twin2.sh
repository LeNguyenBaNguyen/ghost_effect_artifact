#!/bin/zsh
# Addendum 3: twin only if agent-cal ends before 21:15. Pilot dev6 (2 episodes) on rigs A and C; if both are valid the
# stage twin (20) runs on the four rigs; no new episode after 21:45.
cd "${0:A:h}"; . ./env.sh
log=logs/chain_late.log
while pgrep -f "worker_ac.sh" >/dev/null; do sleep 15; done
now=$(date +%s); lim=$(date -j -f "%Y-%m-%d %H:%M" "2026-11-27 21:15" +%s)
if [ $now -ge $lim ]; then echo "$(date) twin not run (agent-cal ended after 21:15)" >> $log; exit 0; fi
echo "$(date) dev6 pilot starts" >> $log
./worker4.sh A dev6 & ./worker4.sh C dev6 & wait
ok=$(python3 -c "
import json,glob
rs=[json.loads(l) for f in glob.glob('runs/dev6/episodes-*.jsonl') for l in open(f)]
print(1 if len(rs)==2 and all(r.get('valid') for r in rs) else 0)")
echo "$(date) dev6 pilot done, both valid: $ok" >> $log
[ "$ok" = 1 ] || exit 0
touch runs/twin/READY
( stopat=$(date -j -f "%Y-%m-%d %H:%M" "2026-11-27 21:45" +%s); while [ $(date +%s) -lt $stopat ]; do sleep 20; done; touch runs/STOP4 ) &
for r in A C D E; do ./worker4.sh $r twin & done; wait
echo "$(date) twin ended" >> $log
