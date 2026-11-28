#!/bin/zsh
# Compact status of the stages of 27 November. Usage: ./status4.sh [seconds to wait first]
cd "${0:A:h}"; setopt nonomatch
if [ -n "$1" ]; then t0=$(date +%s); until [ $(( $(date +%s) - t0 )) -ge $1 ]; do sleep 10; done; fi
c() { cat runs/$1/episodes*.jsonl 2>/dev/null | wc -l | tr -d ' '; }
k() { cat runs/$1/episodes*.jsonl 2>/dev/null | grep -c "$2"; }
echo "$(date +%H:%M) haz $(c haz)/144 inv $(k haz '"valid": false') dup $(k haz '"dup": 1') fc $(k haz '"false_completion": 1') | cmp $(c cmp)/142 inv $(k cmp '"valid": false') dup $(k cmp '"dup": 1') | nofault $(c nofault)/40 | e0v2 $(c e0-device-v2)/36 | el-cmp $(c el-cmp)/48 dup $(k el-cmp '"dup": 1') | el-nf $(c el-nofault)/30 | am-dev $(c agent-models-dev)/8 | am $(c agent-models)/104 dup $(k agent-models '"dup": 1') | load $(uptime | sed 's/.*averages: //')"
