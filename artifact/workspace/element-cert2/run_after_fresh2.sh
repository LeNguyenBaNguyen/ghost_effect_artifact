#!/bin/zsh
# Start the per-world certification as soon as the last agent episodes on emulator-5592 have finished.
cd "${0:A:h}/.."; . ./env.sh
while kill -0 70641 2>/dev/null; do sleep 5; done
date +%s > runs/element-cert2/t_start.txt
python3 element-cert2/cert2_campaign.py --per-world 51 --deadline 1795647240 > runs/element-cert2/run.log 2>&1
date +%s > runs/element-cert2/t_end.txt
