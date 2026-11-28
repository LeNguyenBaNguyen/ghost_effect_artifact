#!/bin/zsh
# (backend3.py: adds the proxy mode `hold`) Start the calendar rigs (emulator + private backend each). Idempotent. Usage: ./start_rigs.sh
cd "${0:A:h}"; . ./env.sh
typeset -A PORT RAD PROX CTL
PORT=(A 5590 C 5594 D 5596 E 5598); RAD=(A 5332 C 5342 D 5352 E 5362); PROX=(A 5333 C 5343 D 5353 E 5363); CTL=(A 19126 C 19136 D 19146 E 19156)
for n in A C D E; do
  s=emulator-${PORT[$n]}
  if ! adb -s $s get-state >/dev/null 2>&1; then
    nohup emulator -avd GX_reframe_$n -port ${PORT[$n]} -no-snapshot -no-boot-anim -no-window -gpu swiftshader_indirect -no-audio > logs/emu-$n.log 2>&1 &
  fi
  if ! nc -z 127.0.0.1 ${PROX[$n]} 2>/dev/null; then
    nohup python3 calendar/backend3.py --dir backend-$n --radicale-port ${RAD[$n]} --proxy-port ${PROX[$n]} --control-port ${CTL[$n]} > logs/backend-$n.log 2>&1 &
  fi
done
for n in A C D E; do
  s=emulator-${PORT[$n]}
  for i in $(seq 1 80); do [ "$(adb -s $s shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && break; sleep 3; done
  adb -s $s root >/dev/null 2>&1; sleep 2
  python3 - <<PY
import sys; sys.path.insert(0, 'calendar')
from rig import Rig
r = Rig('$s', 'backend-$n'); print('$n', '$s', r.redirect()[-40:]); r.wake()
PY
done
adb devices | grep emulator
