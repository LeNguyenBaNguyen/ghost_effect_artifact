#!/bin/sh
# Create the Radicale 3.9.0 environment that workspace/calendar/backend*.py start (path: $GXOLD/runtime/radicale-venv).
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
GXOLD="${GXOLD:-$HERE/../../workspace/legacy}"
python3 -m venv "$GXOLD/runtime/radicale-venv"
"$GXOLD/runtime/radicale-venv/bin/pip" install -r "$HERE/requirements.txt"
"$GXOLD/runtime/radicale-venv/bin/python" -m radicale --version
