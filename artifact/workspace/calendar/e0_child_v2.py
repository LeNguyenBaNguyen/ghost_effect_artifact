#!/usr/bin/env python3
"""Child process for the device crash test: does one phase and is SIGKILLed at a named hook.
phase 1: open the editor, propose, dispatch.   phase 2: reopen the store and recover.
Every commit tap the device received is appended to a journal file, fsynced, before the hook after the tap can fire."""
import argparse, json, os, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "runtime-v2")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, run, sigkill_at  # noqa: E402
from rig import Rig  # noqa: E402
from adapter import CalendarAdapter  # noqa: E402
from campaign import POLICIES  # noqa: E402

ap = argparse.ArgumentParser()
for k in ("db", "serial", "backend", "title", "journal", "hook", "task"):
    ap.add_argument("--" + k, required=True)
ap.add_argument("--begin", type=int, required=True); ap.add_argument("--phase", type=int, required=True)
ap.add_argument("--k", type=int, default=1)
a = ap.parse_args()


class JournalAdapter(CalendarAdapter):
    def dispatch(self, effect, attempt):
        super().dispatch(effect, attempt)
        with open(a.journal, "a") as f:
            f.write(json.dumps(dict(effect_id=effect["effect_id"], attempt=attempt)) + "\n"); f.flush(); os.fsync(f.fileno())


rig = Rig(a.serial, a.backend)
ad = JournalAdapter(rig)
hook = None if a.hook == "none" else sigkill_at(a.hook, a.k)
gw = Gateway(Store(a.db), ad, hook=hook)
args = {"title": a.title, "begin_ms": a.begin}
if a.phase == 1:
    ad.prepare_screen(dict(arguments=args))
    p = gw.propose(a.task, ad.app, "alice", "create_event", args, "local")
    gw.dispatch(p.effect_id)
    print(json.dumps(dict(phase=1, effect_id=p.effect_id, survived=True)))
else:
    out = []
    for e in gw.pending():
        if e["status"] == "PREPARED":
            ad.prepare_screen(dict(arguments=e["arguments"]))
            r = gw.dispatch(e["effect_id"]); out.append(dict(dispatch=r.dispatched, reason=r.reason))
        t = run(POLICIES["local"], e["effect_id"], gateway=gw)
        out.append(dict(status=t.status, reason=t.reason, reissued=t.reissued, authorities=list(t.authorities)))
    print(json.dumps(dict(phase=2, out=out, survived=True)))
