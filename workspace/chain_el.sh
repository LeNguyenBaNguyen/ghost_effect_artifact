#!/bin/zsh
# Element rig, in order: wait for the pilot, then stage el-cmp, then el-nofault.
cd "${0:A:h}"; . ./env.sh
while pgrep -f "element/campaign2.py run --stage dev" >/dev/null; do sleep 5; done
python3 element/campaign2.py run --stage cmp > logs/el2-cmp.log 2>&1
python3 element/campaign2.py run --stage nofault > logs/el2-nofault.log 2>&1
echo "=== $(date) element chain done" >> logs/el2-nofault.log
