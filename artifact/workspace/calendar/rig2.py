#!/usr/bin/env python3
"""Rig extensions for the second campaign (campaign2.py): a device-side network cut, a refresh of the read-back
account only, a background kill and a forced device-idle period. rig.py is unchanged."""
import time
from rig import Rig, DAVX5, ETAR


class Rig2(Rig):
    def net_cut(self, on):
        """Drop the device's traffic to this rig's server port (both accounts use it). Returns True if the cut is in place."""
        rule = "OUTPUT -d 10.0.2.2 -p tcp --dport %d -j DROP" % self.proxy_port
        for _ in range(3):
            self.sh("iptables -D " + rule + " 2>/dev/null")
        if on:
            self.sh("iptables -I " + rule)
        return ("dpt:%d" % self.proxy_port) in self.sh("iptables -L OUTPUT -n | grep DROP")

    def refresh_readback(self, timeout=12):
        """Refresh action: 'Synchronize now' on the read-back account only. It cannot upload the user's event."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.launches += 1
            self.sh("am start -W -n %s/.ui.AccountsActivity" % DAVX5)
            _, nodes = self.nodes()
            dav = [n for n in nodes if n.get("package") == DAVX5]
            title = [n for n in dav if (n.get("text") or "") == "mirror"]
            sync = [n for n in dav if n.get("content-desc") == "Synchronize now"]
            if sync and title:                           # already on the read-back account's screen
                self.tap_node(sync[0]); t = time.time_ns()
                time.sleep(0.4); self.sh("input keyevent 4")
                return t
            if len(title) == 1 and any(n.get("content-desc") == "Sync all accounts" for n in dav):
                self.tap_node(title[0]); time.sleep(1.5)
                _, nodes = self.nodes()
                sync = [n for n in nodes if n.get("package") == DAVX5 and n.get("content-desc") == "Synchronize now"]
                head = [n for n in nodes if n.get("package") == DAVX5 and (n.get("text") or "") == "mirror"]
                if len(sync) == 1 and head:
                    self.tap_node(sync[0]); t = time.time_ns()
                    time.sleep(0.4); self.sh("input keyevent 4")
                    return t
                self.sh("input keyevent 4")
            time.sleep(0.5)
        return None

    def trigger_sync(self, timeout=10):
        """As rig.trigger_sync, but first leaves an account screen if one is open."""
        if "ui.account.AccountActivity" in self.focus():
            self.sh("input keyevent 4"); time.sleep(0.5)
        return super().trigger_sync(timeout)

    def background_kill(self):
        """Memory-pressure style kill: apps go to the background and their processes are killed; scheduled work survives."""
        self.sh("input keyevent 3"); time.sleep(1.0)
        for pkg in (ETAR, DAVX5):
            self.sh("am kill " + pkg)
        return time.time_ns()

    def force_idle(self, seconds):
        """Screen off and forced deep device idle (Doze) for `seconds`, then back."""
        self.sh("dumpsys battery unplug; input keyevent 223; dumpsys deviceidle force-idle")
        state = self.sh("dumpsys deviceidle get deep")
        time.sleep(seconds)
        self.sh("dumpsys deviceidle unforce; dumpsys battery reset")
        self.wake()
        return state
