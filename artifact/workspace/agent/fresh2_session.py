#!/usr/bin/env python3
"""One agent session of the stage agent-fresh2: session.py (frozen) with Executor2.
Extra argument: --window <seconds|none> (rule 2c of the v2 gateway). Everything else as session.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fresh2_executor as fx  # noqa: E402   (binds gx to version 2 first)
import session  # noqa: E402   (frozen)

argv, window = [], None
it = iter(sys.argv[1:])
for a in it:
    if a == "--window":
        v = next(it)
        window = None if v == "none" else float(v)
    else:
        argv.append(a)
sys.argv = [sys.argv[0]] + argv
session.Executor = lambda arm, kill, task_key, db, taplog, marker, wording=None: fx.Executor2(
    arm, kill, task_key, db, taplog, marker, wording=wording, window=window)
session.main()
