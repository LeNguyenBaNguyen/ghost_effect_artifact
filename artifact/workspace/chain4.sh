#!/bin/zsh
# Start the main worker of a calendar rig once its pilot worker has ended.
cd "${0:A:h}"
r=$1
while pgrep -f "worker4.sh $r dev5" >/dev/null; do sleep 5; done
exec ./worker4.sh $r haz,cmp,nofault
