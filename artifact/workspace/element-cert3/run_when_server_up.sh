#!/bin/zsh
# Element extension (stage element-cert3). The Matrix server runs in a container of the Colima VM r5g-claude-ran,
# which this script does not start or stop. It waits until the server answers on 127.0.0.1:8448 (give-up time: $1,
# epoch seconds), then starts emulator 5592 and runs the 135 scheduled episodes.
cd "${0:A:h}/.."; . ./env.sh
giveup=${1:-0}
while ! curl -s -m 3 http://127.0.0.1:8448/_matrix/client/versions | grep -q versions; do
  [ $giveup -gt 0 ] && [ $(date +%s) -gt $giveup ] && { echo "$(date) server never answered; element-cert3 not run" > runs/element-cert3/NOT-RUN.txt; exit 2; }
  sleep 20
done
echo "$(date) server up" > runs/element-cert3/server-up.txt
if ! adb -s emulator-5592 get-state >/dev/null 2>&1; then
  nohup emulator -avd GX_reframe_B -port 5592 -no-snapshot -no-boot-anim -no-window -gpu swiftshader_indirect -no-audio > logs/emu-B3.log 2>&1 &
fi
for i in $(seq 1 100); do [ "$(adb -s emulator-5592 shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
sleep 20
date +%s > runs/element-cert3/t_start.txt
python3 element-cert3/cert3_campaign.py --per-world 45 > runs/element-cert3/run.log 2>&1
date +%s > runs/element-cert3/t_end.txt
