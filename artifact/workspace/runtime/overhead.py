#!/usr/bin/env python3
"""Dispatch-path overhead of the store and gateway on this machine.

    python3 overhead.py            # writes results/overhead.json

For each of `fullfsync` off and on (both with WAL and synchronous=FULL), N new
effects per round are proposed and dispatched through the real gateway with an
adapter whose tap does nothing.  Rounds alternate between the two settings, each
on a fresh database, so that drift in background disk load shows up as a spread
between rounds instead of hiding in one number.  Per effect we time:

    propose      propose() returns: one transaction (effect, attempt, permit, proposal log)
    permit       dispatch() entry until the adapter's tap is called: the permit transaction
    before_tap   propose + permit: what the runtime adds before the tap can be sent
    after_tap    adapter's tap returned until dispatch() returns: the t_dispatched bookkeeping transaction
    total        propose() entry until dispatch() returns

Bytes per effect = database size after a truncating checkpoint / N, for
propose+dispatch only and for a fuller lifecycle (8 readings and a status commit).
This is host-file-system bookkeeping time; it contains no device or adb time.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gx import Gateway, Store, UNRESOLVED, default_normalise  # noqa: E402
from gx.adapter import ActionSpec, Observation  # noqa: E402


class NullAdapter:
    app = "nullapp"
    goal_scopes = ("local",)

    def __init__(self):
        self.t_tap = 0.0

    def normalise(self, operation, arguments):
        return default_normalise(operation, arguments)

    def actions(self, goal_scope):
        return [ActionSpec("search_view", "expose", "local", ("local",))]

    def observe(self, action, effect):
        return Observation(action, 0, "local", time.time(), {})

    def advance(self, action, effect):
        pass

    def native_pending(self, effect):
        return False

    def dispatch(self, effect, attempt):
        self.t_tap = time.perf_counter()


def summary(xs):
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))]
    return {"median_ms": statistics.median(xs) * 1e3, "p95_ms": q(0.95) * 1e3, "mean_ms": statistics.fmean(xs) * 1e3,
            "min_ms": xs[0] * 1e3, "max_ms": xs[-1] * 1e3}


def measure(fullfsync: bool, n: int, workdir: str, round_no: int = 0) -> dict:
    path = os.path.join(workdir, "overhead-%d-%d.db" % (int(fullfsync), round_no))
    load_before = os.getloadavg()[0]
    store = Store(path, fullfsync=fullfsync)
    adapter = NullAdapter()
    gw = Gateway(store, adapter)
    series = {k: [] for k in ("propose", "permit", "before_tap", "after_tap", "total")}
    ids = []
    for i in range(n):
        args = {"title": "Overhead event %d" % i, "when": "2026-12-01 10:00", "where": "Room %d" % (i % 40)}
        t0 = time.perf_counter()
        p = gw.propose("task-%d" % i, "nullapp", "acct", "create_event", args, "local")
        t1 = time.perf_counter()
        r = gw.dispatch(p.effect_id)
        t2 = time.perf_counter()
        assert r.dispatched
        series["propose"].append(t1 - t0)
        series["permit"].append(adapter.t_tap - t1)
        series["before_tap"].append(adapter.t_tap - t0)
        series["after_tap"].append(t2 - adapter.t_tap)
        series["total"].append(t2 - t0)
        ids.append(p.effect_id)
    load_after = os.getloadavg()[0]
    pragmas = store.pragmas()
    store.checkpoint()
    bytes_dispatch = os.path.getsize(path)
    m = min(n, 200)
    for effect_id in ids[:m]:                      # a fuller lifecycle on the first m effects
        for _ in range(8):
            gw.observe(effect_id, "search_view", policy_hash="0" * 64)
        gw.settle(effect_id, UNRESOLVED, "overhead")
    store.checkpoint()
    bytes_full = os.path.getsize(path)
    store.close()
    return {"fullfsync": fullfsync, "n": n, "round": round_no, "pragmas": pragmas, "series": series,
            "loadavg_1min": [load_before, load_after],
            "timing": {k: summary(v) for k, v in series.items()},
            "bytes_per_effect_propose_dispatch": bytes_dispatch / n,
            "bytes_added_per_effect_by_8_readings_and_status": (bytes_full - bytes_dispatch) / m,
            "db_bytes_after_dispatch": bytes_dispatch, "transactions_per_effect": 3}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=600, help="effects per round")
    ap.add_argument("--rounds", type=int, default=5)
    ap.add_argument("--dir", default=None, help="directory for the database files (default: a temp dir under results/)")
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "overhead.json"))
    args = ap.parse_args(argv)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="overhead-", dir=args.dir or os.path.dirname(args.out))
    rounds = []
    try:
        for i in range(args.rounds):
            for fullfsync in (False, True):
                rounds.append(measure(fullfsync, args.n, workdir, i))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    runs = []
    for fullfsync in (False, True):
        mine = [r for r in rounds if r["fullfsync"] == fullfsync]
        pooled = {k: [x for r in mine for x in r["series"][k]] for k in mine[0]["series"]}
        runs.append({"fullfsync": fullfsync, "iterations": len(pooled["total"]), "rounds": len(mine),
                     "pragmas": mine[0]["pragmas"], "timing": {k: summary(v) for k, v in pooled.items()},
                     "round_medians_ms": {k: [r["timing"][k]["median_ms"] for r in mine] for k in ("before_tap", "total")},
                     "round_p95_ms": {k: [r["timing"][k]["p95_ms"] for r in mine] for k in ("before_tap", "total")},
                     "round_loadavg_1min": [r["loadavg_1min"] for r in mine],
                     "bytes_per_effect_propose_dispatch": statistics.fmean(r["bytes_per_effect_propose_dispatch"] for r in mine),
                     "bytes_added_per_effect_by_8_readings_and_status":
                         statistics.fmean(r["bytes_added_per_effect_by_8_readings_and_status"] for r in mine),
                     "transactions_per_effect": 3})
    result = {"n_per_round": args.n, "rounds": args.rounds, "runs": runs,
              "cpu_count": os.cpu_count(),
              "environment": {"python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                              "platform": platform.platform(), "machine": platform.machine(),
                              "fullfsync_effective": sys.platform == "darwin",
                              "database_directory": "a temporary directory next to the output file (same volume as the project)"
                              if not args.dir else args.dir}}
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    for r in runs:
        t = r["timing"]
        print("fullfsync=%-5s n=%d  before tap: median %.3f ms, p95 %.3f ms | propose+dispatch total: median %.3f ms, p95 %.3f ms "
              "| round medians of total %s ms | %.0f bytes/effect"
              % (r["fullfsync"], r["iterations"], t["before_tap"]["median_ms"], t["before_tap"]["p95_ms"], t["total"]["median_ms"],
                 t["total"]["p95_ms"], ", ".join("%.3f" % x for x in r["round_medians_ms"]["total"]),
                 r["bytes_per_effect_propose_dispatch"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
