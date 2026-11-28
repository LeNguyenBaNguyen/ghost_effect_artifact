#!/bin/zsh
# After the main worker of a calendar rig has ended: the emulator crash-kill test on the hardened runtime.
cd "${0:A:h}"; . ./env.sh
r=$1; part=$2
while pgrep -f "worker4.sh $r " >/dev/null || pgrep -f "chain4.sh $r" >/dev/null; do sleep 20; done
python3 calendar/e0_device_v2.py --rig $r --part $part --parts 4 --reps 2 > logs/e0v2-$r.log 2>&1
echo "=== $(date) e0-device-v2 part $part done on $r" >> logs/e0v2-$r.log
