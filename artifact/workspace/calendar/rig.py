#!/usr/bin/env python3
"""Device rig for the calendar stack (Etar 1.0.57 + DAVx5 4.5.21-ose + Radicale 3.9.0) in the reframe experiments.

The GUI helpers follow the 24 November harness (testbed/caldav_planner.py, caldav_fault_case.py: intents, resource
ids, the "Sync all accounts" control), re-implemented here with the serial, ports and store as parameters so that
several isolated rigs can run side by side. Nothing here reads server state on behalf of the runtime: server_copies()
and local_rows() are ground truth for grading only.
"""
import json, os, re, subprocess, time, urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

DAVX5, ETAR = "at.bitfire.davdroid", "ws.xsoh.etar"
SA_EVENTS = "content://com.android.calendar/events?caller_is_syncadapter=true&account_name=%s&account_type=bitfire.at.davdroid"


class Rig:
    def __init__(self, serial, backend_dir, adb="adb"):
        self.serial, self.base = serial, [adb, "-s", serial]
        self.backend = Path(backend_dir)
        cfg = json.loads((self.backend / "backend.json").read_text())
        self.control_port, self.proxy_port = cfg["control_port"], cfg["proxy_port"]
        self.store = self.backend / "radicale-store" / "collection-root" / "alice" / "cal"
        self.acquisitions = 0          # screen dumps taken (uiautomator), the unit of GUI acquisition cost
        self.fg = {}                   # package -> seconds launched to the foreground by us (approximate)
        self.last_hits = []
        self.launches = 0              # activities we brought to the foreground

    # ------------------------------------------------------------------ plumbing
    def sh(self, cmd, timeout=60):
        return subprocess.run(self.base + ["shell", cmd], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout).stdout.strip()

    def nodes(self):
        self.acquisitions += 1
        xml = self.sh("uiautomator dump /sdcard/gx_ui.xml >/dev/null && cat /sdcard/gx_ui.xml; rm -f /sdcard/gx_ui.xml")
        return xml, (list(ET.fromstring(xml[xml.index("<"):]).iter("node")) if "<" in xml else [])

    def tap_node(self, node):
        x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.get("bounds")))
        self.sh("input tap %d %d" % ((x1 + x2) // 2, (y1 + y2) // 2))
        return [(x1 + x2) // 2, (y1 + y2) // 2]

    def focus(self):
        return self.sh('dumpsys window | grep -E "mCurrentFocus"')

    def redirect(self):
        """Send the sync app's stored server address (10.0.2.2:5233) to this rig's proxy port."""
        rule = "OUTPUT -d 10.0.2.2 -p tcp --dport 5233 -j DNAT --to-destination 10.0.2.2:%d" % self.proxy_port
        if "to:10.0.2.2:%d" % self.proxy_port not in self.sh("iptables -t nat -L OUTPUT -n"):
            self.sh("iptables -t nat -F OUTPUT; iptables -t nat -A " + rule)
        return self.sh("iptables -t nat -L OUTPUT -n | tail -1")

    def control(self, action, payload):
        req = urllib.request.Request("http://127.0.0.1:%d/%s" % (self.control_port, action), json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.load(r)

    # ------------------------------------------------------------------ ground truth (grading only)
    def server_copies(self, nonce):
        return sorted(p.name for p in self.store.glob("*.ics") if nonce in p.read_text(encoding="utf-8", errors="replace"))

    def local_rows(self, nonce):
        out = self.sh("content query --uri content://com.android.calendar/events --projection "
                      "_id:title:dirty:deleted:account_name --where \"title='%s' AND deleted=0\"" % nonce)
        return [] if out.startswith("No result") else [l for l in out.splitlines() if l.startswith("Row:")]

    # ------------------------------------------------------------------ fixture
    def reset_scheduler(self):
        """Isolated-effect fixture, as on 24 November: clear the sync app's queued work before an effect is issued."""
        self.sh("am force-stop " + DAVX5)
        for suffix in ("", "-shm", "-wal"):
            self.sh("rm -f /data/data/%s/no_backup/androidx.work.workdb%s" % (DAVX5, suffix))
        self.sh("cmd jobscheduler cancel -u 0 " + DAVX5)
        self.sh("am start -W -n %s/.ui.AccountsActivity" % DAVX5)

    def cleanup(self, accounts=("alice",)):
        self.sh("am force-stop " + ETAR)
        for acc in accounts:
            self.sh("content delete --uri '%s' --where \"title LIKE 'gx:%%'\"" % (SA_EVENTS % acc))
        removed = 0
        for p in self.store.glob("*.ics"):
            if "gx:" in p.read_text(encoding="utf-8", errors="replace"):
                p.unlink(); removed += 1
        return removed

    def dirty(self):
        return self.sh("content query --uri content://com.android.calendar/events --projection _id:title:dirty "
                       "--where 'dirty=1 AND deleted=0'")

    def wake(self):
        self.sh("input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard")

    # ------------------------------------------------------------------ the consequential action
    def open_edit(self, nonce, begin_ms):
        self.sh("am force-stop " + ETAR)
        self.sh("am start -W -n %s/com.android.calendar.EditEventActivity -a android.intent.action.INSERT "
                "-t vnd.android.cursor.item/event --es title '%s' --el beginTime %d --el endTime %d"
                % (ETAR, nonce, begin_ms, begin_ms + 3_600_000))
        time.sleep(3)

    def edit_screen_up(self):
        _, nodes = self.nodes()
        return any(n.get("package") == ETAR and (n.get("resource-id") or "").endswith("/action_done") for n in nodes)

    def tap_done(self, timeout=20):
        """The commit tap: Etar's DONE on the edit screen. Returns the tap point and time, or None."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            _, nodes = self.nodes()
            for n in nodes:
                if n.get("package") == ETAR and (n.get("resource-id") or "").endswith("/action_done"):
                    return dict(at=self.tap_node(n), utc_ns=time.time_ns())
            time.sleep(0.5)
        return None

    # ------------------------------------------------------------------ observation and advance actions
    def read_view(self, view, nonce, account=None):
        """GUI read of Etar. Returns (value, rows): value 1 if a row titled with the nonce is shown, 0 if the view
        loaded without one, None if the view could not be verified. rows = number of matching rows shown."""
        self.launches += 1
        if view == "search":
            self.sh("am start -S -W -n %s/com.android.calendar.SearchActivity -a android.intent.action.SEARCH "
                    "--es query '%s'" % (ETAR, nonce))
        elif view == "agenda":
            self.sh("am start -S -W -n %s/com.android.calendar.AllInOneActivity -a android.intent.action.MAIN" % ETAR)
        else:
            raise ValueError(view)
        deadline, value, rows, xml = time.monotonic() + 10, None, 0, ""
        while time.monotonic() < deadline:
            xml, nodes = self.nodes()
            etar = [n for n in nodes if n.get("package") == ETAR]
            ids = {(n.get("resource-id") or "").split("/")[-1]: n for n in etar}
            footer = any((n.get("text") or "").startswith("Touch to view events after") for n in etar)
            q = ids.get("search_src_text")
            loaded = footer and (view == "agenda" or (q is not None and (q.get("text") or "") == nonce))
            hits = [n for n in etar if (n.get("resource-id") or "").endswith("/title") and (n.get("text") or "") == nonce]
            if hits and loaded:                 # rows and the list footer are both drawn: the list is complete
                value, rows = 1, len(hits)
                break
            if loaded:
                time.sleep(1.5)
                xml, nodes = self.nodes()
                hits = [n for n in nodes if n.get("package") == ETAR and (n.get("resource-id") or "").endswith("/title")
                        and (n.get("text") or "") == nonce]
                value, rows = (1 if hits else 0), len(hits)
                break
            time.sleep(0.5)
        self.last_hits = hits if value == 1 else []
        return value, rows, xml

    def trigger_sync(self, timeout=10):
        """Advance action: the sync app's own 'Sync all accounts' control. Creates no request of ours."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.launches += 1
            self.sh("am start -W -n %s/.ui.AccountsActivity" % DAVX5)
            _, nodes = self.nodes()
            t = [n for n in nodes if n.get("package") == DAVX5 and n.get("content-desc") == "Sync all accounts"]
            if len(t) == 1:
                self.tap_node(t[0])
                return time.time_ns()
            time.sleep(0.5)
        return None

    # ------------------------------------------------------------------ faults
    def force_stop_apps(self):
        for pkg in (ETAR, DAVX5):
            self.sh("am force-stop " + pkg)
        return time.time_ns()
