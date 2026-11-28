#!/bin/zsh
# Restart the workers of rigs A, C, D between two episodes with a stage list that includes late2.
cd "${0:A:h}"; . ./env.sh
for r in A C D; do
  n=$(grep -c "worker $r stopped" logs/w3-$r.log)
  touch runs/STOP-$r
  while [ $(grep -c "worker $r stopped" logs/w3-$r.log) -le $n ]; do sleep 3; done
  rm -f runs/STOP-$r
  nohup ./worker3.sh $r late,late2,cert3 >/dev/null 2>&1 &
done
