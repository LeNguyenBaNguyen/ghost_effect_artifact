#!/bin/zsh
# Certification, then evaluation, then the device crash test. Policies are frozen in runs/FROZEN-POLICIES.json.
cd "${0:A:h}"; . ./env.sh
echo "=== $(date) cert"; ./run_stage.sh cert
echo "=== $(date) eval"; ./run_stage.sh eval
echo "=== $(date) e0-device"
i=0; for n in A C D E; do nohup python3 calendar/e0_device.py --rig $n --part $i --parts 4 --reps 2 > logs/e0dev-$n.log 2>&1 & i=$((i+1)); done; wait
echo "=== $(date) all stages done"
