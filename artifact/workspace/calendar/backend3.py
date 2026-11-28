#!/usr/bin/env python3
"""Calendar backend for the reframe experiments: Radicale (own store) plus the fault proxy, on private ports.

backend3.py = backend.py plus two fault modes, `hold` and `vanish` (round 3: held like `hold`, then dropped unforwarded),
and (class HoldFaults below): the armed request is kept in the proxy
for the number of seconds in <state dir>/hold_s.txt before it is forwarded to the server, and its reply is dropped.
The other modes go through faultproxy.Faults unchanged.

Reuses, unmodified, faultproxy.py from the 24 November testbed (imported from its directory, read-only).
  python3 backend.py --dir <state dir> [--radicale-port 5332 --proxy-port 5333 --control-port 19126]
The emulator still talks to 10.0.2.2:5233 (that URL is stored in the sync app's account); rig.redirect() installs
a NAT rule on the emulator that sends it to --proxy-port instead, so the 24 November backend is never touched.
"""
import argparse, os, signal, subprocess, sys, threading, time, urllib.request
from pathlib import Path
OLD = Path(os.environ.get("GXOLD", str(Path(__file__).resolve().parent.parent / "legacy")))
sys.path.insert(0, str(OLD / "testbed"))
from faultproxy import Journal, Faults, http_proxy, control_server  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--dir", required=True); ap.add_argument("--radicale-port", type=int, default=5332)
ap.add_argument("--proxy-port", type=int, default=5333); ap.add_argument("--control-port", type=int, default=19126)
ap.add_argument("--barrier-timeout", type=float, default=60)
a = ap.parse_args()
D = Path(a.dir).resolve(); D.mkdir(parents=True, exist_ok=True); store = D / "radicale-store"
conf = D / "radicale.conf"
conf.write_text("[server]\nhosts = 127.0.0.1:%d\n[auth]\ntype = none\n[rights]\ntype = owner_only\n[storage]\n"
                "filesystem_folder = %s\n[logging]\nlevel = info\n" % (a.radicale_port, store.as_posix()))
log = open(D / "radicale.log", "ab")
child = subprocess.Popen([str(OLD / "runtime/radicale-venv/bin/python"), "-m", "radicale", "--config", str(conf)],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
for _ in range(60):
    try:
        urllib.request.urlopen("http://127.0.0.1:%d/.web/" % a.radicale_port, timeout=1); break
    except OSError:
        time.sleep(0.3)
else:
    child.kill(); raise SystemExit("Radicale did not start")
req = urllib.request.Request("http://127.0.0.1:%d/alice/cal/" % a.radicale_port, method="MKCALENDAR",
                             headers={"Authorization": "Basic YWxpY2U6YWxpY2VwYXNz"})
try:
    urllib.request.urlopen(req, timeout=5)
except urllib.error.HTTPError:
    pass
journal = D / ("proxy-%d.jsonl" % time.time())


class HoldFaults(Faults):
    """Adds mode `hold`: a request that left the phone and reaches the server late (late commit, reply lost)."""
    MODES = Faults.MODES | {"hold", "vanish"}

    def configure(self, mode, request_id=None):
        with self.lock:
            if self.arm and self.arm["mode"] in ("hold", "vanish") and not self.arm["released"].is_set():
                self.arm["released"].set()          # a hold whose forward was refused upstream never reaches a barrier
        return super().configure(mode, request_id)

    def select(self, rid):
        mode, a = super().select(rid)
        if mode == "hold":
            try:
                hold_s = float((D / "hold_s.txt").read_text().strip())
            except (OSError, ValueError):
                hold_s = 0.0
            a["hold_s"], a["held_at"] = hold_s, time.time()
            self.log.emit("HOLD_BEGIN", arm_id=a["id"], request_id=rid, hold_s=hold_s)
            time.sleep(hold_s)
            self.log.emit("HOLD_END", arm_id=a["id"], request_id=rid, held_s=round(time.time() - a["held_at"], 2))
        elif mode == "vanish":                      # round 3: held as long as `hold`, then never forwarded (true absence)
            try:
                hold_s = float((D / "hold_s.txt").read_text().strip())
            except (OSError, ValueError):
                hold_s = 0.0
            a["hold_s"], a["held_at"] = hold_s, time.time()
            self.log.emit("VANISH_BEGIN", arm_id=a["id"], request_id=rid, hold_s=hold_s)
            time.sleep(hold_s)
            a["reached"].set(); a["released"].set()
            self.log.emit("VANISH_DROP", arm_id=a["id"], request_id=rid, held_s=round(time.time() - a["held_at"], 2))
            raise ConnectionAbortedError("vanish: request dropped in the proxy, never forwarded")
        return mode, a

    def after_accept(self, rid, mode, a, **receipt):
        if mode != "hold":
            return super().after_accept(rid, mode, a, **receipt)
        self.log.emit("UPSTREAM_ACCEPT", request_id=rid, arm_id=a["id"], **receipt)
        self.log.emit("LATE_COMMIT_REPLY_DROP", request_id=rid, arm_id=a["id"], held_s=round(time.time() - a["held_at"], 2))
        a["reached"].set(); a["released"].set()
        return True


faults = HoldFaults(Journal(journal), barrier_timeout=a.barrier_timeout)
servers = [http_proxy("http://127.0.0.1:%d" % a.radicale_port, "caldav", faults, listen=("127.0.0.1", a.proxy_port)),
           control_server(faults, listen=("127.0.0.1", a.control_port))]
stop = threading.Event()
for sig in (signal.SIGINT, signal.SIGTERM):
    signal.signal(sig, lambda *_: stop.set())
for s in servers:
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
(D / "backend.json").write_text('{"pid": %d, "radicale_port": %d, "proxy_port": %d, "control_port": %d, "journal": "%s"}'
                                % (os.getpid(), a.radicale_port, a.proxy_port, a.control_port, journal.name))
print("backend ready", flush=True)
try:
    while not stop.wait(1):
        pass
finally:
    for s in servers:
        s.shutdown(); s.server_close()
    child.terminate()
