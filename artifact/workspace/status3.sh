#!/bin/zsh
cd "${0:A:h}"; setopt nonomatch
c() { cat runs/$1/episodes-*.jsonl 2>/dev/null | wc -l | tr -d ' '; }
inv() { cat runs/$1/episodes-*.jsonl 2>/dev/null | grep -c '"valid": false'; }
dup() { cat runs/$1/episodes-*.jsonl 2>/dev/null | grep -c '"dup": 1'; }
fc() { cat runs/$1/episodes-*.jsonl 2>/dev/null | grep -c '"false_completion": 1'; }
echo "$(date +%H:%M) cert3 $(c cert3)/614 inv $(inv cert3) dup $(dup cert3) fc $(fc cert3) | late $(c late)/180 inv $(inv late) dup $(dup late) | late2 $(c late2)/45 inv $(inv late2) dup $(dup late2) | user $(c userpath)/30 inv $(inv userpath) | el $(c element-cert3)/135 | workers $(pgrep -f worker3.sh | wc -l | tr -d ' ') | synapse $(curl -s -m 2 http://127.0.0.1:8448/_matrix/client/versions | grep -c versions)"
