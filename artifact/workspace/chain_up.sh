#!/bin/zsh
# Rig $1: wait for its queue worker to stop, run the user-path stage (shared claims), then rejoin the queue.
cd "${0:A:h}"; . ./env.sh
r=$1
while pgrep -f "worker3.sh $r " >/dev/null; do sleep 3; done
rm -f runs/STOP-$r
python3 calendar/userpath.py run --rig $r --stage userpath >> logs/userpath2-$r.log 2>&1
date +%s > runs/userpath/t_end-$r.txt
./worker3.sh $r late,late2,cert3
