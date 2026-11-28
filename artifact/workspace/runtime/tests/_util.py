"""Shared test rig: a store on disk, a simulated world, an adapter and a gateway."""
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gx import EventBus, Gateway, Store, Wait, active  # noqa: E402
from gx.simapp import SimAdapter, SimWorld  # noqa: E402

ARGS = {"title": "Lunch with Bob", "when": "2026-11-26 12:00"}


class Rig:
    def __init__(self, mode="clean", hook=None, adapter_kw=None, gateway_kw=None, **world_kw):
        self.dir = tempfile.mkdtemp(prefix="gx-test-")
        self.path = os.path.join(self.dir, "store.db")
        self.bus = EventBus()
        self.world = SimWorld(None, mode, events=self.bus, **world_kw)
        self.adapter_kw = adapter_kw or {}
        self.gateway_kw = gateway_kw or {}
        self.adapter = SimAdapter(self.world, **self.adapter_kw)
        self.store = Store(self.path, clock=self.world.now)
        self.gw = Gateway(self.store, self.adapter, hook=hook, **self.gateway_kw)

    def restart(self, hook=None):
        """Drop the gateway and the connection, reopen the store from disk."""
        try:
            self.store.close()
        except Exception:
            pass
        self.adapter = SimAdapter(self.world, **self.adapter_kw)
        self.store = Store(self.path, clock=self.world.now)
        self.gw = Gateway(self.store, self.adapter, hook=hook, **self.gateway_kw)
        return self.gw

    def propose(self, task="t1", goal="remote", args=None, **kw):
        return self.gw.propose(task, "simapp", "acct", "create_event", dict(args or ARGS), goal, **kw)

    def policy(self, goal="remote", **kw):
        kw.setdefault("waits", (Wait("event", 10.0, "sync_finished"), Wait("fixed", 5.0)))
        return active(self.adapter, goal, **kw)

    def run(self, policy, effect_id):
        from gx import run
        return run(policy, effect_id, gateway=self.gw, clock=self.world.now, sleep=self.world.sleep, events=self.bus)

    def close(self):
        try:
            self.store.close()
        except Exception:
            pass
        self.world.close()
        shutil.rmtree(self.dir, ignore_errors=True)


class RigCase(unittest.TestCase):
    def rig(self, *a, **kw):
        r = Rig(*a, **kw)
        self.addCleanup(r.close)
        return r
