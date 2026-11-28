#!/bin/zsh
# After the crash-kill stage on a calendar rig: the twin-world pilot (dev6), then the twin stage once it is released.
cd "${0:A:h}"; . ./env.sh
r=$1
sleep 60
while pgrep -f "worker4.sh $r " >/dev/null || pgrep -f "chain4.sh $r" >/dev/null || pgrep -f "chain_e0v2.sh $r " >/dev/null || pgrep -f "e0_device_v2.py --rig $r " >/dev/null; do sleep 20; done
./worker4.sh $r dev6,twin
