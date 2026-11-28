#!/bin/zsh
# Rig E: construction pilots of late2 (dev4), then the user-path stage, then the shared queue.
cd "${0:A:h}"; . ./env.sh
./worker3.sh E dev4
date +%s > runs/userpath/t_start.txt
python3 calendar/userpath.py run --rig E --stage userpath >> logs/userpath-E.log 2>&1
date +%s > runs/userpath/t_end.txt
./worker3.sh E late,late2,cert3
