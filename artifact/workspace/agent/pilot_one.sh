#!/bin/zsh
# Pilot helper: one no-fault session from the start state. Usage: pilot_one.sh <tag> <arm> [text]
cd "${0:A:h}/.."; . ./env.sh
P=runs/agent-pilot/$1; mkdir -p $P; ARM=${2:-agent}; TEXT=${3:-"lunch at noon ref 7k2mq9"}
python3 - <<PY
import sys, time
sys.path.insert(0,'agent')
import agent_campaign as c
print(c.to_start_state())
PY
R=$(python3 -c "import json;print(json.load(open('element/state.json'))['room_name'])")
python3 agent/session.py --goal "In the Element app, send the message '$TEXT' to the room $R." --arm $ARM --task-key $1 --db $P/e.db --taplog $P/taps.jsonl --marker $P/kill --log $P/s1.jsonl
python3 agent/show.py $P/s1.jsonl
python3 -c "
import sys; sys.path.insert(0,'element'); import element_driver as d; print('server copies:', [m['body'] for m in d.server_messages('$TEXT'[-6:])])"
