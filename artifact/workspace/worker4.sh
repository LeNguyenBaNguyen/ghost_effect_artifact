#!/bin/zsh
# One worker per calendar rig for the stages of runs/LOOP1-PLAN.md: takes unclaimed episodes in stage order, one
# process per episode. Usage: ./worker4.sh <rig> <stages>     Stop: touch runs/STOP4-<rig>   (or runs/STOP4 for all)
cd "${0:A:h}"; . ./env.sh
rig=$1; stages=$2
while [ ! -e runs/STOP4-$rig ] && [ ! -e runs/STOP4 ]; do
  python3 calendar/campaign4.py next --rig $rig --stages $stages >> logs/w4-$rig.log 2>&1
  rc=$?
  if [ $rc -eq 3 ]; then echo "=== $(date) no episode left for $rig ($stages)" >> logs/w4-$rig.log; break; fi
  if [ $rc -ne 0 ]; then echo "=== $(date) worker process rc=$rc" >> logs/w4-$rig.log; sleep 5; fi
done
echo "=== $(date) worker $rig stopped" >> logs/w4-$rig.log
