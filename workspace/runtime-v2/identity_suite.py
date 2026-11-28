#!/usr/bin/env python3
"""A no-fault suite of tasks with more than one wanted commit: which wanted commits does the gateway refuse?

    python3 identity_suite.py        # writes results/identity_suite.json

Nothing fails in these tasks. Every second proposal is a commit that the user wants, so every refusal is a false one.
The real `Gateway.propose` and `dispatch` of runtime-v2 are used on the simulated app in its `clean` mode.

Cases (second proposal relative to the first)
  A  same task, a different message
  B  same task, the same message again
  C  another task, the same message, 30 s after the first was confirmed
  D  another task, the same message, while the first is still open
  E  another task, a different message
Slot naming
  none     the caller names no slot (what an intercepted, unaware agent does): every proposal has slot 0
  named    the caller numbers the operations of a kind within the task
  content  the interception derives the slot from the normalised arguments (a hash)
Rules: 1+2 (default), and 1+2 with rule 2c at W = 600 s.
"""
import hashlib, json, os, sys, tempfile
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import gx  # noqa: E402
from gx import Gateway, Store, EventBus, run  # noqa: E402
from gx.simapp import SimWorld, SimAdapter  # noqa: E402

APP, ACCOUNT, OP, GOAL, N = "simapp", "alice", "send_message", "local", 20
BODIES = ["lunch at noon", "the report is ready", "call me after five", "bring the blue folder", "see you at the gate"]


def slot_of(naming, index, adapter, args):
    if naming == "none":
        return 0
    if naming == "named":
        return index
    return int(hashlib.sha256(adapter.normalise(OP, args).encode()).hexdigest()[:8], 16) % (2 ** 31)


def one(case, naming, window, i):
    bus = EventBus()
    world = SimWorld(None, "clean", events=bus)
    d = tempfile.mkdtemp(prefix="gx-ids-")
    store = Store(os.path.join(d, "store.db"), clock=world.now)
    ad = SimAdapter(world)
    gw = Gateway(store, ad, rule2_confirmed_window_s=window)
    pol = gx.passive(ad, GOAL, horizon_s=60.0, name="suite-passive")
    a1 = {"text": "%s ref %04d" % (BODIES[i % len(BODIES)], i), "room": "r1"}
    a2 = dict(a1) if case in ("B", "C", "D") else {"text": "%s ref %04d" % (BODIES[(i + 1) % len(BODIES)], i + 5000), "room": "r1"}
    k1, k2 = "task-1", ("task-1" if case in ("A", "B") else "task-2")
    p1 = gw.propose(k1, APP, ACCOUNT, OP, a1, GOAL, slot=slot_of(naming, 0, ad, a1))
    gw.dispatch(p1.effect_id)
    if case != "D":
        run(pol, p1.effect_id, gateway=gw, clock=world.now, sleep=world.sleep, events=bus)
        world.sleep(30.0)
    first = gw.effect(p1.effect_id)["status"]
    p2 = gw.propose(k2, APP, ACCOUNT, OP, a2, GOAL, slot=slot_of(naming, 1, ad, a2))
    sent = False
    if p2.dispatchable:
        sent = gw.dispatch(p2.effect_id).dispatched
    store.close()
    return dict(first_status=first, resolution=p2.resolution, rule=p2.rule, refused=not sent, taps=len(world.taps()))


if __name__ == "__main__":
    out = {"n_per_cell": N, "gx_version": gx.__version__, "cells": {}}
    for window, wname in ((None, "r12"), (600.0, "r12c")):
        for naming in ("none", "named", "content"):
            for case in "ABCDE":
                rows = [one(case, naming, window, i) for i in range(N)]
                out["cells"]["%s|%s|%s" % (wname, naming, case)] = dict(
                    n=N, refused=sum(r["refused"] for r in rows), taps_two=sum(1 for r in rows if r["taps"] == 2),
                    resolutions=sorted({r["resolution"] for r in rows}), first_status=sorted({r["first_status"] for r in rows}))
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "results", "identity_suite.json"), "w"), indent=1)
    for k, v in out["cells"].items():
        print(k, v["refused"], "/", v["n"], v["resolutions"], v["first_status"])
