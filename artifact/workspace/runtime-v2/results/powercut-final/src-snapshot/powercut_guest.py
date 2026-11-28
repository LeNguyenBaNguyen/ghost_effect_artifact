#!/usr/bin/env python3
"""The guest side of the power-cut test (runs INSIDE the VM; see powercut.py for the host side).

    work    propose, dispatch and settle effects against a store on the VM's own disk, and send one
            journal line to the host for every commit the store acknowledged and for every tap
    audit   after the VM was cut and restarted: reopen the store and compare it with the host journal

The journal goes over a TCP connection to a listener on the host.  A line is acknowledged by the
host (appended and flushed there) before the workload takes its next step, so the journal is never
behind the workload by more than the one line in flight.

    PROPOSED  sent after propose() returned (the effect row and its permit are claimed durable)
    PERMIT    sent from the crash point after the permit commit and before the tap
    TAP       the tap itself: adapter.dispatch() is "send this line to the host"
    STATUS    sent after settle() / abandon() returned

Standard library only; written for the VM's Python (3.12).
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gx import ABANDONED, CONFIRMED, UNRESOLVED, Gateway, Store  # noqa: E402
from gx.adapter import ActionSpec, Observation, default_normalise  # noqa: E402
from gx.audit import audit  # noqa: E402


class Journal:
    def __init__(self, host, port):
        self.sock = socket.create_connection((host, port), timeout=30)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.reader = self.sock.makefile("rb")

    def line(self, **record):
        self.sock.sendall((json.dumps(record, sort_keys=True) + "\n").encode())
        if self.reader.readline() != b"k\n":          # the host has appended and flushed it
            raise RuntimeError("journal host went away")


class PowerAdapter:
    """The 'device': its tap is a journal line on the host, which survives the cut."""
    app = "powerapp"
    goal_scopes = ("remote",)

    def __init__(self, journal):
        self.journal = journal

    def normalise(self, operation, arguments):
        return default_normalise(operation, arguments)

    def actions(self, goal_scope):
        return [ActionSpec("readback_view", "expose", "remote", ("remote",))]

    def observe(self, action, effect):
        return Observation(action, 1, "remote", time.time(), {})

    def advance(self, action, effect):
        pass

    def native_pending(self, effect):
        return False

    def dispatch(self, effect, attempt):
        self.journal.line(k="TAP", e=effect["effect_id"], a=attempt)


def work(args):
    os.makedirs(os.path.dirname(args.store), exist_ok=True)
    Store(args.store, synchronous=args.sync).close()      # schema
    os.sync()                                             # the empty store is on disk in both modes
    store = Store(args.store, synchronous=args.sync)
    journal = Journal(args.host, args.port)

    def hook(name, context):
        if name == "after_permit_commit_before_tap":
            journal.line(k="PERMIT", e=context["effect_id"], a=context["attempt"])

    gw = Gateway(store, PowerAdapter(journal), hook=hook)
    journal.line(k="READY", cycle=args.cycle, sync=args.sync, pragmas=store.pragmas(), pid=os.getpid(),
                 python=sys.version.split()[0])
    i = 0
    while True:
        kind = i % 5
        p = gw.propose("c%d-task-%d" % (args.cycle, i), "powerapp", "acct", "create_event",
                       {"title": "power cut %d/%d" % (args.cycle, i)}, "remote")
        journal.line(k="PROPOSED", e=p.effect_id, i=i)
        if kind == 4 and i % 10 == 4:                      # the user abandons before anything was sent
            gw.abandon(p.effect_id, {"user_accepted": True, "by": "powercut"})
            journal.line(k="STATUS", e=p.effect_id, s=ABANDONED)
            i += 1
            continue
        gw.dispatch(p.effect_id)                           # PERMIT and TAP lines are sent from inside
        if kind in (0, 1, 2):
            reading = gw.observe(p.effect_id, "readback_view")
            gw.settle(p.effect_id, CONFIRMED, "powercut", reading.obs_id)
            journal.line(k="STATUS", e=p.effect_id, s=CONFIRMED)
        elif kind == 3:
            gw.settle(p.effect_id, UNRESOLVED, "powercut")
            journal.line(k="STATUS", e=p.effect_id, s=UNRESOLVED)
        else:
            gw.abandon(p.effect_id, {"user_accepted": True, "by": "powercut"})
            journal.line(k="STATUS", e=p.effect_id, s=ABANDONED)
        i += 1


def _sh(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception as exc:                               # evidence only; never fails the audit
        return "error: %s" % exc


def audit_store(args):
    out = {"cycle": args.cycle, "store": args.store, "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version}
    if getattr(args, "evidence", True):                    # how the guest came back (Linux guest only)
        out["boot_id"] = _sh("cat /proc/sys/kernel/random/boot_id")
        out["ext4_recovery_lines"] = _sh("sudo dmesg | grep -ciE 'EXT4-fs \\(vda1\\).*recover'")
        out["previous_boot_orderly_shutdown"] = _sh(
            "sudo journalctl -b -1 --no-pager 2>/dev/null | grep -ciE 'Reached target.*(Shutdown|Power-Off|Reboot)|systemd-shutdown'")
    out["files"] = {name: (os.path.getsize(args.store + suffix) if os.path.exists(args.store + suffix) else None)
                    for name, suffix in (("db", ""), ("wal", "-wal"), ("shm", "-shm"))}
    with open(args.journal) as fh:
        lines = [json.loads(line) for line in fh if line.strip()]
    out["journal_lines"] = len(lines)
    out["journal_by_kind"] = {}
    for rec in lines:
        out["journal_by_kind"][rec["k"]] = out["journal_by_kind"].get(rec["k"], 0) + 1
    out["last_journal_kind"] = lines[-1]["k"] if lines else None

    problems = {"store_missing": 0, "open_failed": None, "integrity": None, "tap_without_committed_permit": [],
                "lost_PROPOSED": [], "lost_PERMIT": [], "lost_STATUS": []}
    if out["files"]["db"] is None:
        problems["store_missing"] = 1
        out.update(problems=problems, usable=False)
        return out
    if args.keep:                                          # raw files as they came back, before any recovery
        os.makedirs(args.keep, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(args.store + suffix):
                subprocess.run(["cp", args.store + suffix, os.path.join(args.keep, "store.db" + suffix)], check=False)
    try:
        raw = sqlite3.connect(args.store, timeout=30)
        problems["integrity"] = [r[0] for r in raw.execute("PRAGMA integrity_check")][:5]
        raw.close()
        store = Store(args.store)                          # the runtime's own reopen, synchronous=FULL
        pending = len(store.pending())
        effects = {e["effect_id"]: e for e in store.effects()}
        permits = {(r["logical_id"], r["attempt_no"]): r["state"] for r in store.db.execute("SELECT * FROM permits")}
        store.close()
    except Exception as exc:
        problems["open_failed"] = "%s: %s" % (type(exc).__name__, exc)
        out.update(problems=problems, usable=False)
        return out
    out["usable"] = problems["integrity"] == ["ok"]
    acked = set()
    for n, rec in enumerate(lines):
        kind, eid = rec["k"], rec.get("e")
        if kind == "PROPOSED":
            acked.add(eid)
            if eid not in effects:
                problems["lost_PROPOSED"].append(n)
        elif kind == "PERMIT":
            if permits.get((eid, rec["a"])) != "consumed":
                problems["lost_PERMIT"].append(n)
        elif kind == "TAP":
            if permits.get((eid, rec["a"])) != "consumed":       # I1 under power loss
                problems["tap_without_committed_permit"].append(n)
        elif kind == "STATUS":
            if eid not in effects or effects[eid]["status"] != rec["s"]:
                problems["lost_STATUS"].append(n)
    taps = [{"effect_id": r["e"], "attempt": r["a"]} for r in lines if r["k"] == "TAP"]
    report = audit(args.store, taps, known_effect_ids=sorted(acked))
    out["gx_audit"] = {"ok": report["ok"], "violations": {k: len(v) for k, v in report["violations"].items()},
                       "examples": [m for v in report["violations"].values() for m in v][:5],
                       "max_taps_per_permit": report["max_taps_per_permit"],
                       "store_clock_went_backwards": report.get("store_clock_went_backwards")}
    if report.get("store_clock_went_backwards"):          # how far: the largest backward step in the transition log
        raw = sqlite3.connect(args.store, timeout=30)
        times = [r[0] for r in raw.execute("SELECT t FROM transitions ORDER BY seq")]
        raw.close()
        out["gx_audit"]["largest_backward_step_s"] = round(max(a - b for a, b in zip(times, times[1:])), 6)
    out["effects_in_store"] = len(effects)
    out["effects_acked"] = len(acked)
    out["effects_in_store_not_acked"] = len(set(effects) - acked)       # durable, but the ack line was never sent: legal
    out["pending_after_restart"] = pending
    out["statuses"] = {}
    for e in effects.values():
        out["statuses"][e["status"]] = out["statuses"].get(e["status"], 0) + 1
    out["counts"] = {k: (len(v) if isinstance(v, list) else v) for k, v in problems.items()}
    out["problems"] = {k: (v[:10] if isinstance(v, list) else v) for k, v in problems.items()}
    out["first_lost_line"] = min([v[0] for k, v in problems.items() if isinstance(v, list) and v and k.startswith("lost")],
                                 default=None)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("work")
    w.add_argument("--store", required=True)
    w.add_argument("--sync", required=True, choices=("FULL", "OFF", "NORMAL"))
    w.add_argument("--host", default="host.lima.internal")
    w.add_argument("--port", type=int, required=True)
    w.add_argument("--cycle", type=int, required=True)
    a = sub.add_parser("audit")
    a.add_argument("--store", required=True)
    a.add_argument("--journal", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--cycle", type=int, required=True)
    a.add_argument("--keep", default=None)
    args = ap.parse_args(argv)
    if args.cmd == "work":
        work(args)
        return 0
    result = audit_store(args)
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
