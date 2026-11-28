#!/bin/zsh
# Second campaign: acquisition by horizon, baselines, then per-world certification. Policies are the frozen ones.
cd "${0:A:h}"; . ./env.sh
for st in acq base cert2; do echo "=== $(date) $st"; ./run_stage2.sh $st; done
pmset -g log | grep -E " Sleep  | Wake  | DarkWake  " | tail -40 > logs/pmset-after-campaign2.log
echo "=== $(date) all stages of campaign 2 done"
