#!/bin/zsh
# One worker per calendar rig for stage agent-cal. Usage: ./worker_ac.sh <rig> <models>    Stop: touch runs/STOP-AC
cd "${0:A:h}"; . ./env.sh
rig=$1; models=$2
while [ ! -e runs/STOP-AC ]; do
  python3 agent/cal_campaign.py next --rig $rig --stage ${3:-main} --models "$models" >> logs/ac-$rig.log 2>&1
  rc=$?
  if [ $rc -eq 3 ]; then echo "=== $(date) no episode left for $rig" >> logs/ac-$rig.log; break; fi
  if [ $rc -ne 0 ]; then echo "=== $(date) rc=$rc" >> logs/ac-$rig.log; sleep 5; fi
done
