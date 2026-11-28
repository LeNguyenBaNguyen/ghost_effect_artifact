#!/usr/bin/env python3
"""Guest power-cut test of the store (host side).  See RESULTS.md for what it does and does not test.

    python3 powercut.py                      # 44 cuts with FULL, 44 with OFF, 12 with NORMAL -> results/powercut.json
    python3 powercut.py --summarise          # rebuild results/powercut.json from results/powercut/cycles.jsonl

One cycle:
  1. the VM `colima-gx-power` is running (profile gx-power, started with --activate=false);
  2. a listener on the host's loopback writes every line it receives to a journal file on the host,
     flushes it and answers; the guest reaches it as host.lima.internal;
  3. powercut_guest.py `work` runs inside the VM against a store on the VM's own ext4 disk;
  4. after a random delay the VM is cut: `limactl stop --force colima-gx-power`, which sends SIGKILL
     to the process that owns the virtual machine (Lima's vz driver and host agent are one process);
     the guest gets no shutdown signal and its page cache is gone;
  5. the VM is started again and powercut_guest.py `audit` reopens the store and compares it with
     the host journal.

The host itself never loses power.  Only the profile gx-power is touched; the active Docker context
is read before and after every cycle and must not change.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import socket
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(ROOT, "results")
OUT_DIR = os.path.join(RES, "powercut")
PROFILE, INSTANCE = "gx-power", "colima-gx-power"
ENV = dict(os.environ, LIMA_HOME=os.path.expanduser("~/.colima/_lima"), DOCKER_CONTEXT="colima-gx-power",
           PYTHONDONTWRITEBYTECODE="1")
GUEST_DIR = "/var/tmp/gxpower"
# The guest runs a frozen copy of the runtime, taken when the campaign starts, so that editing gx/
# while the campaign runs cannot change what is under test.  Same path inside the VM (home is mounted).
SNAPSHOT = os.path.join(OUT_DIR, "src-snapshot")
GUEST = os.path.join(SNAPSHOT, "powercut_guest.py")


def take_snapshot():
    import shutil
    if os.path.isdir(SNAPSHOT):
        return False
    os.makedirs(os.path.join(SNAPSHOT, "gx"))
    for name in sorted(os.listdir(os.path.join(ROOT, "gx"))):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(ROOT, "gx", name), os.path.join(SNAPSHOT, "gx", name))
    shutil.copy2(os.path.join(ROOT, "powercut_guest.py"), GUEST)
    return True


def sh(cmd, timeout=300, check=False):
    proc = subprocess.run(cmd, env=ENV, capture_output=True, text=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError("%s failed (%d): %s" % (" ".join(cmd), proc.returncode, proc.stderr[-400:]))
    return proc


def guest(args, timeout=300, check=False):
    return sh(["limactl", "shell", "--workdir", "/", INSTANCE, "--"] + list(args), timeout=timeout, check=check)


def vm_status():
    out = sh(["limactl", "list", "--format", "{{.Name}} {{.Status}}"]).stdout
    for line in out.splitlines():
        name, _, status = line.partition(" ")
        if name == INSTANCE:
            return status.strip()
    return "Missing"


def start_vm():
    t0 = time.time()
    proc = sh(["colima", "start", PROFILE, "--activate=false"], timeout=600)
    if proc.returncode != 0 or vm_status() != "Running":
        raise RuntimeError("colima start failed: %s" % proc.stderr[-600:])
    return time.time() - t0


def docker_context():
    return subprocess.run(["docker", "context", "show"], capture_output=True, text=True).stdout.strip()


class JournalServer(threading.Thread):
    """Appends every received line to `path`, flushes, then answers `k`."""

    def __init__(self, path):
        super().__init__(daemon=True)
        self.path = path
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.lines = 0
        self.last_t = None
        self.last_kind = None
        self.ready = threading.Event()
        self.stop = False

    def run(self):
        self.sock.settimeout(1.0)
        conn = None
        while not self.stop and conn is None:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
        if conn is None:
            return
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(1.0)
        buf = b""
        with open(self.path, "ab") as fh:
            while not self.stop:
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    fh.write(line + b"\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                    self.lines += 1
                    self.last_t = time.time()
                    self.last_kind = json.loads(line).get("k")
                    if self.last_kind == "READY":
                        self.ready.set()
                    try:
                        conn.sendall(b"k\n")
                    except OSError:
                        break
        try:
            conn.close()
        except OSError:
            pass

    def close(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass


def one_cycle(cycle, mode, delay_s, keep_store):
    rec = {"cycle": cycle, "mode": mode, "planned_delay_s": delay_s, "wall_start": time.time(), "mono_start": time.monotonic()}
    rec["docker_context_before"] = docker_context()
    if vm_status() != "Running":
        rec["vm_start_s_before"] = round(start_vm(), 1)
    store = "%s/c%03d/store.db" % (GUEST_DIR, cycle)
    journal = os.path.join(OUT_DIR, "journal-c%03d.jsonl" % cycle)
    for path in (journal,):
        if os.path.exists(path):
            os.remove(path)
    guest(["rm", "-rf", os.path.dirname(store)])
    server = JournalServer(journal)
    server.start()
    work = subprocess.Popen(["limactl", "shell", "--workdir", "/", INSTANCE, "--", "python3", GUEST, "work", "--store", store,
                             "--sync", mode, "--port", str(server.port), "--cycle", str(cycle)],
                            env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        if not server.ready.wait(60):
            work.kill()
            rec["error"] = "workload did not start: %s" % work.stderr.read().decode(errors="replace")[-400:]
            return rec
        t_ready = time.time()
        time.sleep(delay_s)
        rec["lines_before_cut"] = server.lines
        rec["workload_alive_at_cut"] = work.poll() is None
        t_cut = time.time()
        cut = sh(["limactl", "stop", "--force", INSTANCE], timeout=60)
        rec["cut_command"] = "limactl stop --force " + INSTANCE
        rec["cut_returncode"] = cut.returncode
        rec["cut_sigkill_logged"] = "Sending SIGKILL" in (cut.stderr + cut.stdout)
        rec["cut_took_s"] = round(time.time() - t_cut, 3)
        # The ssh connection-sharing master of the dead VM is left behind by the cut; remove it (this instance only).
        subprocess.run(["pkill", "-f", '/%s/ssh\\.sock' % INSTANCE], capture_output=True)
        rec["workload_s"] = round(t_cut - t_ready, 3)
        time.sleep(0.3)
        rec["journal_lines"] = server.lines
        rec["last_line_age_at_cut_s"] = None if server.last_t is None else round(t_cut - server.last_t, 4)
        rec["last_kind_host"] = server.last_kind
    finally:
        server.close()
        try:
            work.wait(timeout=20)
        except subprocess.TimeoutExpired:
            work.kill()
        work.stderr.close()
    rec["vm_status_after_cut"] = vm_status()
    rec["vm_restart_s"] = round(start_vm(), 1)
    out = os.path.join(OUT_DIR, "audit-c%03d.json" % cycle)
    args = ["python3", GUEST, "audit", "--store", store, "--journal", journal, "--out", out, "--cycle", str(cycle)]
    if keep_store:
        args += ["--keep", os.path.join(OUT_DIR, "store-c%03d" % cycle)]
    a = guest(args, timeout=300)
    if a.returncode != 0 or not os.path.exists(out):
        rec["error"] = "audit failed: %s" % a.stderr[-600:]
        return rec
    with open(out) as fh:
        rec["audit"] = json.load(fh)
    guest(["rm", "-rf", os.path.dirname(store)])
    rec["docker_context_after"] = docker_context()
    rec["wall_s"] = round(time.time() - rec["wall_start"], 1)
    rec["host_slept_s"] = round((time.time() - rec["wall_start"]) - (time.monotonic() - rec["mono_start"]), 2)
    return rec


def source_digest():
    """SHA-256 of every source file the guest workload and audit execute."""
    out = {}
    for path in sorted(os.path.join(SNAPSHOT, "gx", n) for n in os.listdir(os.path.join(SNAPSHOT, "gx")) if n.endswith(".py")) + [GUEST]:
        with open(path, "rb") as fh:
            out[os.path.relpath(path, SNAPSHOT)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def live_digest():
    """The same files in the working tree, to say at the end whether they still equal the snapshot."""
    out = {}
    for rel in source_digest():
        path = os.path.join(ROOT, rel)
        if os.path.exists(path):
            with open(path, "rb") as fh:
                out[rel] = hashlib.sha256(fh.read()).hexdigest()
    return out


def read_journal(cycle):
    import gzip
    path = os.path.join(OUT_DIR, "journal-c%03d.jsonl" % cycle)
    opener = open
    if not os.path.exists(path):
        path, opener = path + ".gz", gzip.open
    with opener(path, "rt") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def abandon_order_by_journal(cycle):
    """For a cycle in which gx.audit said "permit of <effect>#<n> consumed after the effect was
    abandoned": what order did the HOST see?  Returns (messages, of which the host journal has the
    PERMIT line before the ABANDONED line)."""
    import re
    lines = read_journal(cycle["cycle"])
    said = contradicted = 0
    for message in cycle["audit"]["gx_audit"]["examples"]:
        m = re.match(r"permit of (fx-[0-9a-f]+)#(\d+) consumed after the effect was abandoned", message)
        if not m:
            continue
        said += 1
        permit = next((i for i, r in enumerate(lines) if r["k"] == "PERMIT" and r["e"] == m.group(1) and r["a"] == int(m.group(2))), None)
        gone = next((i for i, r in enumerate(lines) if r["k"] == "STATUS" and r["e"] == m.group(1) and r["s"] == "ABANDONED"), None)
        contradicted += int(permit is not None and gone is not None and permit < gone)
    return said, contradicted


def summarise(cycles, meta):
    out = dict(meta, modes={})
    for mode in sorted({c["mode"] for c in cycles}):
        rows = [c for c in cycles if c["mode"] == mode]
        ok = [c for c in rows if "audit" in c and not c.get("error")]
        counts = lambda key: [c["audit"].get("counts", {}).get(key, 0) for c in ok if c["audit"].get("usable")]
        lost = lambda c: sum(c["audit"].get("counts", {}).get(k, 0) for k in ("lost_PROPOSED", "lost_PERMIT", "lost_STATUS"))
        unusable = [c for c in ok if not c["audit"].get("usable")]
        with_loss = [c for c in ok if c["audit"].get("usable") and lost(c) > 0]
        with_tap = [c for c in ok if c["audit"].get("usable") and c["audit"]["counts"]["tap_without_committed_permit"] > 0]
        gx_viol = [c for c in ok if c["audit"].get("usable") and not c["audit"]["gx_audit"]["ok"]]
        last = {}
        for c in ok:
            k = str(c["audit"].get("last_journal_kind"))
            last[k] = last.get(k, 0) + 1
        out["modes"][mode] = {
            "cycles": len(rows), "cycles_audited": len(ok), "errors": len(rows) - len(ok),
            "cut_landed_while_workload_alive": sum(1 for c in ok if c.get("workload_alive_at_cut")),
            "sigkill_logged": sum(1 for c in ok if c.get("cut_sigkill_logged")),
            "guest_ext4_recovery_seen": sum(1 for c in ok if str(c["audit"].get("ext4_recovery_lines", "0")) not in ("0", "")),
            "guest_previous_boot_orderly_shutdown": sum(
                1 for c in ok if str(c["audit"].get("previous_boot_orderly_shutdown", "0")) not in ("0", "")),
            "store_unusable": len(unusable),
            "store_unusable_examples": [{"cycle": c["cycle"], "problems": c["audit"].get("problems")} for c in unusable[:3]],
            "cycles_with_tap_without_committed_permit": len(with_tap),
            "taps_without_committed_permit": sum(counts("tap_without_committed_permit")),
            "cycles_with_lost_acknowledged_commit": len(with_loss),
            "lost_acknowledged_commits": sum(lost(c) for c in ok if c["audit"].get("usable")),
            "lost_by_kind": {k: sum(counts("lost_" + k)) for k in ("PROPOSED", "PERMIT", "STATUS")},
            "cycles_with_gx_audit_violation": len(gx_viol),
            "gx_audit_violations": {k: sum(c["audit"]["gx_audit"]["violations"].get(k, 0) for c in ok if c["audit"].get("usable"))
                                    for k in ("I1", "I2", "I3", "I4", "I5", "SM", "EX")},
            "gx_audit_examples": [m for c in gx_viol[:3] for m in c["audit"]["gx_audit"]["examples"][:2]],
            "gx_audit_violation_cycles": [c["cycle"] for c in gx_viol][:20],
            "gx_audit_abandon_order_messages": sum(abandon_order_by_journal(c)[0] for c in gx_viol) if mode == "FULL" else None,
            "gx_audit_abandon_order_contradicted_by_host_journal": sum(abandon_order_by_journal(c)[1] for c in gx_viol)
            if mode == "FULL" else None,
            "gx_audit_messages_total": sum(sum(c["audit"]["gx_audit"]["violations"].values()) for c in gx_viol),
            "cycles_where_the_store_clock_went_backwards": sum(
                1 for c in ok if c["audit"].get("usable") and c["audit"]["gx_audit"].get("store_clock_went_backwards")),
            "largest_backward_step_s": max([c["audit"]["gx_audit"].get("largest_backward_step_s", 0) for c in ok
                                            if c["audit"].get("usable")], default=0),
            "max_taps_per_permit": max([c["audit"]["gx_audit"]["max_taps_per_permit"] for c in ok if c["audit"].get("usable")],
                                       default=0),
            "journal_lines_total": sum(c["audit"]["journal_lines"] for c in ok),
            "taps_total": sum(c["audit"]["journal_by_kind"].get("TAP", 0) for c in ok),
            "acknowledged_commits_total": sum(sum(c["audit"]["journal_by_kind"].get(k, 0) for k in ("PROPOSED", "PERMIT", "STATUS"))
                                              for c in ok),
            "effects_in_store_total": sum(c["audit"].get("effects_in_store", 0) for c in ok),
            "effects_in_store_not_acked_total": sum(c["audit"].get("effects_in_store_not_acked", 0) for c in ok),
            "last_journal_line_before_cut": last,
            "workload_s_min_max": [min((c["workload_s"] for c in ok), default=None), max((c["workload_s"] for c in ok), default=None)],
            "last_line_age_at_cut_ms_max": max((1000 * c["last_line_age_at_cut_s"] for c in ok
                                                if c.get("last_line_age_at_cut_s") is not None), default=None),
            "last_line_age_at_cut_ms_min": min((1000 * c["last_line_age_at_cut_s"] for c in ok
                                                if c.get("last_line_age_at_cut_s") is not None), default=None),
            "vm_restart_s_median": sorted(c["vm_restart_s"] for c in ok)[len(ok) // 2] if ok else None,
            "host_slept_cycles": sum(1 for c in rows if abs(c.get("host_slept_s", 0)) > 2.0),
            "docker_context_changed": sum(1 for c in rows if c.get("docker_context_before") != c.get("docker_context_after")
                                          and "docker_context_after" in c),
            "smallest_failing_cycle": min((c["cycle"] for c in with_loss + with_tap + unusable + gx_viol), default=None),
        }
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--modes", default="FULL:44,OFF:44,NORMAL:12", help="synchronous mode:number of cuts, comma separated")
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--min-delay", type=float, default=2.0)
    ap.add_argument("--max-delay", type=float, default=9.0)
    ap.add_argument("--summarise", action="store_true")
    ap.add_argument("--keep-first", type=int, default=1, help="copy the raw store of the first N cycles of each mode to the host")
    ap.add_argument("--tag", default="", help="a second campaign: results/powercut-<tag>/ and results/powercut_<tag>.json")
    args = ap.parse_args(argv)
    global OUT_DIR, SNAPSHOT, GUEST
    if args.tag:
        OUT_DIR = os.path.join(RES, "powercut-" + args.tag)
        SNAPSHOT = os.path.join(OUT_DIR, "src-snapshot")
        GUEST = os.path.join(SNAPSHOT, "powercut_guest.py")
    os.makedirs(OUT_DIR, exist_ok=True)
    log = os.path.join(OUT_DIR, "cycles.jsonl")
    meta_path = os.path.join(OUT_DIR, "meta.json")
    if not args.summarise:
        take_snapshot()
        rng = random.Random(args.seed)
        modes = {m.split(":")[0]: int(m.split(":")[1]) for m in args.modes.split(",")}
        plan = [(m, rng.uniform(args.min_delay, args.max_delay)) for m, n in modes.items() for _ in range(n)]
        rng.shuffle(plan)
        done = set()
        if os.path.exists(log):
            with open(log) as fh:
                done = {json.loads(line)["cycle"] for line in fh if line.strip()}
        if vm_status() != "Running":
            start_vm()
        info = guest(["sh", "-c", "uname -r; python3 --version; python3 -c 'import sqlite3; print(sqlite3.sqlite_version)'; "
                      "findmnt -no FSTYPE,OPTIONS /; cat /sys/block/vda/queue/write_cache; "
                      "cat /proc/sys/vm/dirty_expire_centisecs /proc/sys/vm/dirty_writeback_centisecs"]).stdout.split("\n")
        meta = {"seed": args.seed, "planned_cycles": modes, "delay_s": [args.min_delay, args.max_delay],
                "host": platform.platform(), "lima": sh(["limactl", "--version"]).stdout.strip(),
                "colima": sh(["colima", "version"]).stdout.strip().splitlines()[0],
                "vm": {"profile": PROFILE, "instance": INSTANCE, "vm_type": "vz", "cpus": 1, "memory_gib": 2,
                       "guest_info": [x for x in info if x]},
                "cut_command": "limactl stop --force " + INSTANCE, "source_sha256": source_digest(),
                "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        with open(meta_path, "w") as fh:
            json.dump(meta, fh, indent=1, sort_keys=True)
        kept = {}
        for cycle, (mode, delay) in enumerate(plan):
            keep = kept.get(mode, 0) < args.keep_first
            kept[mode] = kept.get(mode, 0) + 1
            if cycle in done:
                continue
            try:
                rec = one_cycle(cycle, mode, delay, keep)
            except Exception as exc:
                rec = {"cycle": cycle, "mode": mode, "error": "%s: %s" % (type(exc).__name__, exc)}
            with open(log, "a") as fh:
                fh.write(json.dumps(rec, sort_keys=True) + "\n")
            a = rec.get("audit", {})
            print("cycle %3d %-4s %5.1fs lines=%s usable=%s counts=%s gx=%s %s" % (
                cycle, mode, delay, rec.get("journal_lines"), a.get("usable"), a.get("counts"),
                (a.get("gx_audit") or {}).get("ok"), rec.get("error", "")), flush=True)
    with open(log) as fh:
        cycles = [json.loads(line) for line in fh if line.strip()]
    with open(meta_path) as fh:
        meta = json.load(fh)
    ended = max((c["wall_start"] + c.get("wall_s", 0) for c in cycles if "wall_start" in c), default=time.time())
    meta["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(ended))
    live = live_digest()
    meta["source_files_changed_since_snapshot"] = sorted(k for k, d in meta["source_sha256"].items() if live.get(k) != d)
    result = summarise(cycles, meta)
    with open(os.path.join(RES, "powercut_%s.json" % args.tag if args.tag else "powercut.json"), "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(json.dumps({m: {k: v[k] for k in ("cycles_audited", "store_unusable", "cycles_with_tap_without_committed_permit",
                                            "cycles_with_lost_acknowledged_commit", "lost_acknowledged_commits",
                                            "cycles_with_gx_audit_violation")} for m, v in result["modes"].items()}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
