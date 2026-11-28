#!/bin/zsh
# Optional. Forwards the local model port to an Ollama server on another machine (the experiments used a GPU server).
# Replaces the original tunnel.sh, which held a private host name, user name and key path.
#   GX_MODEL_SSH       user@host of the model server (required)
#   GX_MODEL_SSH_KEY   private key file (optional)
#   GX_LOCAL_PORT      local port the harness calls (default 11435: agent/models_campaign.py, agent/cal_campaign.py)
#   GX_REMOTE_PORT     Ollama port on the server (default 11434)
# Stop: touch runs/STOP-TUNNEL and end the ssh process.
cd "${0:A:h}"
: "${GX_MODEL_SSH:?set GX_MODEL_SSH=user@model-host}"
mkdir -p logs
while [ ! -e runs/STOP-TUNNEL ]; do
  ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=20 -o ServerAliveCountMax=3 \
      ${GX_MODEL_SSH_KEY:+-o IdentitiesOnly=yes -i "$GX_MODEL_SSH_KEY"} \
      -L 127.0.0.1:${GX_LOCAL_PORT:-11435}:127.0.0.1:${GX_REMOTE_PORT:-11434} "$GX_MODEL_SSH"
  echo "$(date) tunnel ended, restarting" >> logs/tunnel.log; sleep 3
done
