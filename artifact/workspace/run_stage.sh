#!/bin/zsh
# Run one campaign stage on the four calendar rigs in parallel. Usage: ./run_stage.sh <dev|cert|eval> [tag]
cd "${0:A:h}"; . ./env.sh
stage=$1; tag=${2:-}
i=0
for n in A C D E; do
  extra=(); [ -n "$tag" ] && extra=(--tag $tag)
  nohup python3 calendar/campaign.py run --stage $stage --rig $n --part $i --parts 4 $extra > logs/$stage${tag:+-$tag}-$n.log 2>&1 &
  i=$((i+1))
done
wait
echo "=== $(date) stage $stage ${tag} done"
