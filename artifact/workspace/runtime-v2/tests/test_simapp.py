import os
import tempfile
import unittest

import _util  # noqa: F401

from gx import Adapter, EventBus, default_normalise, source_groups
from gx.simapp import MODES, SimAdapter, SimWorld

EFFECT = {"effect_id": "fx-1", "arguments_normalised": "c1", "goal_scope": "remote"}


class SimAppTest(unittest.TestCase):
    def world(self, mode, **kw):
        bus = EventBus()
        w = SimWorld(None, mode, events=bus, **kw)
        self.addCleanup(w.close)
        return w, SimAdapter(w), bus

    def read(self, a, action):
        return a.observe(action, EFFECT).value

    def test_docstring_says_test_double(self):
        import gx.simapp
        self.assertIn("TEST DOUBLE", gx.simapp.__doc__)
        self.assertIn("not a model of any real app", gx.simapp.__doc__)

    def test_adapter_shape(self):
        w, a, _ = self.world("clean")
        self.assertIsInstance(a, Adapter)
        names = {s.name: s for s in a.actions("remote")}
        self.assertEqual({s.effect_class for s in names.values()}, {"expose", "refresh", "advance", "create", "unknown"})
        self.assertEqual((names["readback_view"].origin, names["readback_view"].bears_on), ("remote", ("remote",)))
        self.assertNotIn("readback_view", {s.name for s in a.actions("local")})
        g = source_groups(a.actions("remote"))
        self.assertEqual(g["list_view"], g["stale_cache_view"])
        self.assertNotEqual(g["list_view"], g["search_view"])
        self.assertEqual(a.normalise("op", {"b": " X,  y! ", "a": 1}), default_normalise("op", {"a": 1, "b": "x y"}))

    def test_reply_lost_then_idempotent_native_resend(self):
        w, a, bus = self.world("applied_reply_lost")
        a.dispatch(EFFECT, 1)
        self.assertEqual(w.truth("c1")["server_instances"], 1)          # committed
        self.assertIs(a.native_pending(EFFECT), True)                    # but the app still holds it
        self.assertEqual(self.read(a, "outbox_view"), 1)
        mark = bus.mark()
        w.trigger_sync()
        w.trigger_sync()                                                 # resending twice changes nothing
        self.assertEqual(w.truth("c1")["server_instances"], 1)
        self.assertEqual(w.truth("c1")["resends"], 2)
        self.assertEqual(bus.since(mark), [])                            # the sync takes sync_duration_s
        w.sleep(2)
        self.assertIs(a.native_pending(EFFECT), False)
        self.assertIn("sync_finished", [e.name for e in bus.since(mark)])

    def test_a_tap_through_the_screen_is_a_new_request(self):
        w, a, _ = self.world("applied_reply_lost")
        a.dispatch(EFFECT, 1)
        a.dispatch(EFFECT, 2)                                            # a controller reissue
        self.assertEqual(w.truth("c1")["server_instances"], 2)
        self.assertEqual([(t["attempt"], t["request_id"]) for t in w.taps()], [(1, "rq-1"), (2, "rq-2")])

    def test_readback_lag(self):
        w, a, _ = self.world("clean", readback_lag_s=10.0)
        a.dispatch(EFFECT, 1)
        self.assertEqual(self.read(a, "readback_view"), 0)               # on the server, not yet in the read-back view
        self.assertEqual(self.read(a, "search_view"), 1)
        w.sleep(10)
        self.assertEqual(self.read(a, "readback_view"), 1)

    def test_not_applied_and_late_commit_after_a_negative_reading(self):
        w, a, _ = self.world("not_applied")
        a.dispatch(EFFECT, 1)
        self.assertEqual([self.read(a, v) for v in ("search_view", "list_view", "outbox_view", "readback_view")], [0, 0, 0, 0])
        w.sleep(1000)
        self.assertEqual(w.truth("c1")["server_instances"], 0)
        w, a, _ = self.world("applies_late", late_delay_s=20.0, readback_lag_s=0.0)
        a.dispatch(EFFECT, 1)
        self.assertEqual([self.read(a, v) for v in ("search_view", "readback_view")], [0, 0])
        self.assertIs(a.native_pending(EFFECT), False)
        w.sleep(20)
        self.assertEqual([self.read(a, v) for v in ("search_view", "readback_view")], [1, 1])

    def test_stale_cache_shares_a_source_until_refreshed(self):
        w, a, _ = self.world("clean", stale_cache=True)
        a.dispatch(EFFECT, 1)
        self.assertEqual([self.read(a, v) for v in ("list_view", "stale_cache_view", "search_view")], [0, 0, 1])
        token = a.state_token("list_view", EFFECT)
        self.assertEqual(token, a.state_token("stale_cache_view", EFFECT))
        a.advance("refresh_list", EFFECT)
        self.assertEqual([self.read(a, v) for v in ("list_view", "stale_cache_view")], [1, 1])
        self.assertNotEqual(a.state_token("list_view", EFFECT), token)
        again = a.state_token("list_view", EFFECT)
        a.advance("refresh_list", EFFECT)                                # nothing new: the token stays
        self.assertEqual(a.state_token("list_view", EFFECT), again)

    def test_fault_applies_to_listed_attempts_or_taps(self):
        w, a, _ = self.world("not_applied")
        a.dispatch(EFFECT, 1)
        a.dispatch(EFFECT, 2)
        self.assertEqual(w.truth("c1")["server_instances"], 1)           # only attempt 1 is faulted
        w, a, _ = self.world("not_applied", fault_attempts=(), fault_taps=(2,))
        a.dispatch(EFFECT, 1)
        a.dispatch(dict(EFFECT, effect_id="fx-2"), 1)
        self.assertEqual((w.effect_instances("remote", "fx-1"), w.effect_instances("remote", "fx-2")), (1, 0))

    def test_connectivity_and_relaunch_raise_events(self):
        w, a, bus = self.world("pending_not_sent")
        a.dispatch(EFFECT, 1)
        w.set_connectivity(False)
        a.advance("trigger_sync", EFFECT)
        w.sleep(5)
        self.assertEqual(w.truth("c1")["server_instances"], 0)
        mark = bus.mark()
        w.set_connectivity(True)
        w.sleep(2)
        w.relaunch_app()
        self.assertEqual([e.name for e in bus.since(mark)], ["connectivity_restored", "sync_finished", "app_relaunched"])
        self.assertEqual(w.truth("c1")["server_instances"], 1)

    def test_world_survives_on_disk_with_its_clock(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "world.db")
        w = SimWorld(path, "applies_late", late_delay_s=30.0)
        SimAdapter(w).dispatch(EFFECT, 1)
        now = w.now()
        w.close()
        w2 = SimWorld.open(path)
        self.addCleanup(w2.close)
        self.assertEqual((w2.now(), w2.mode, w2.params["late_delay_s"], len(w2.taps())), (now, "applies_late", 30.0, 1))
        w2.sleep(31)
        self.assertEqual(w2.truth("c1")["server_instances"], 1)
        with self.assertRaises(ValueError):
            SimWorld(None, "nonsense")
        self.assertEqual(set(MODES), {"applied_reply_lost", "not_applied", "applies_late", "pending_not_sent", "clean"})


if __name__ == "__main__":
    unittest.main()
