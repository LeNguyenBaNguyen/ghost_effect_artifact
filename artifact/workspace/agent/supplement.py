#!/usr/bin/env python3
"""Supplement to the main run, decided AFTER the main run had finished early (23:31): more W0 and none episodes with
the frozen code, towards the originally requested 10 per arm. Own seed and order; results are reported separately
from the frozen plan. No frozen file is changed: this script only gives agent_campaign a schedule for stage "supp".
  python3 agent/supplement.py --deadline EPOCH"""
import random, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent_campaign as c


def schedule(stage):
    assert stage == "supp"
    rng = random.Random(c.SEED + 24)
    eps = []
    for b in range(5):
        block = [(a, "W0") for a in c.ARMS] + [("agent", "none"), ("runtime", "none")]
        rng.shuffle(block)
        for arm, world in block:
            i = len(eps)
            eps.append(dict(id="ag-supp-%03d-%s-%s" % (i, arm, world), stage="supp", index=i, block=b, arm=arm, world=world))
    return eps


c.schedule = schedule
sys.argv = [sys.argv[0], "run", "--stage", "supp"] + sys.argv[1:]
c.main()
