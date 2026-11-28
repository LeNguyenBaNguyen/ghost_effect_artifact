#!/usr/bin/env python3
"""Calendar backend for the reframe experiments: Radicale (own store) plus the fault proxy, on private ports.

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
faults = Faults(Journal(journal), barrier_timeout=a.barrier_timeout)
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
