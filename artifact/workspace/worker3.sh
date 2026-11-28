#!/bin/zsh
# One worker per rig: takes unclaimed episodes of the given stages (priority order), one process per episode.
# Usage: ./worker3.sh <rig> <stages>      e.g. ./worker3.sh A late,cert3     Stop: touch runs/STOP-<rig>
cd "${0:A:h}"; . ./env.sh
rig=$1; stages=$2
while [ ! -e runs/STOP-$rig ]; do
  python3 calendar/campaign3.py next --rig $rig --stages $stages >> logs/w3-$rig.log 2>&1
  rc=$?
  if [ $rc -eq 3 ]; then echo "=== $(date) no episode left for $rig ($stages)" >> logs/w3-$rig.log; break; fi
  if [ $rc -ne 0 ]; then echo "=== $(date) worker process rc=$rc" >> logs/w3-$rig.log; sleep 5; fi
done
echo "=== $(date) worker $rig stopped" >> logs/w3-$rig.log
