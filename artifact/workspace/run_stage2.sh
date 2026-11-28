#!/bin/zsh
# Run one stage of calendar/campaign2.py on the four calendar rigs in parallel. Usage: ./run_stage2.sh <dev2|acq|base|cert2> [tag]
cd "${0:A:h}"; . ./env.sh
stage=$1; tag=${2:-}
i=0
for n in A C D E; do
  extra=(); [ -n "$tag" ] && extra=(--tag $tag)
  nohup python3 calendar/campaign2.py run --stage $stage --rig $n --part $i --parts 4 $extra > logs/$stage${tag:+-$tag}-$n.log 2>&1 &
  i=$((i+1))
done
wait
echo "=== $(date) stage $stage ${tag} done"
