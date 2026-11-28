import time
import unittest

from _util import RigCase

from gx import CONFIRMED, PENDING, Backoff, EventBus, Scheduler, event_driven, fixed
from gx.scheduler import _next_tick


class StrategyTest(unittest.TestCase):
    def test_one_interface(self):
        f, e = fixed(10), event_driven(("sync_finished",), Backoff(5, 2, 30))
        self.assertEqual((f.name, e.name), ("fixed", "event_driven"))
        self.assertEqual([f.next_check(100, t, 3) for t in (100, 104, 110, 119.9)], [110, 110, 120, 120])
        self.assertEqual([e.next_check(0, 100, m) for m in range(5)], [105, 110, 120, 130, 130])
        with self.assertRaises(ValueError):
            fixed(0)
        with self.assertRaises(ValueError):
            event_driven(())

    def test_grid(self):
        self.assertEqual(_next_tick(0, 0, 5), 5)
        self.assertEqual(_next_tick(0, 5, 5), 10)
        self.assertEqual(_next_tick(0, 4.999, 5), 5)

    def test_event_bus(self):
        bus = EventBus()
        clock = {"t": 0.0}
        sleeps = []

        def sleep(dt):
            sleeps.append(dt)
            clock["t"] += dt
            if clock["t"] >= 3.0 and not bus.since(0, ("sync_finished",)):
                bus.raise_event("sync_finished", app="a")
        mark = bus.mark()
        hits = bus.wait_any(("sync_finished",), mark, 10.0, lambda: clock["t"], sleep, quantum=1.0, app="a")
        self.assertEqual([h.name for h in hits], ["sync_finished"])
        self.assertEqual(clock["t"], 3.0)
        self.assertEqual(bus.wait_any(("sync_finished",), bus.mark(), 6.0, lambda: clock["t"], sleep, quantum=1.0), [])
        self.assertEqual(clock["t"], 6.0)
        self.assertEqual(bus.since(mark, ("sync_finished",), app="other-app"), [])
        self.assertEqual(len(bus.since(mark, None, app=None)), 1)


class SchedulerTest(RigCase):
    def setup(self, n=4, mode="pending_not_sent", **world_kw):
        r = self.rig(mode, **world_kw)
        ids = []
        for i in range(n):
            p = r.propose(task="t%d" % i, args={"title": "event %d" % i})
            r.gw.dispatch(p.effect_id)
            ids.append(p.effect_id)
        return r, ids

    def scheduler(self, r, strategy, **kw):
        return Scheduler(r.gw, r.policy(), strategy, clock=r.world.now, sleep=r.world.sleep, events=r.bus, **kw)

    def test_both_strategies_resolve_and_event_driven_wakes_less(self):
        """The read-back view lags 40 s behind the server: polling every 5 s mostly finds nothing new."""
        reports = {}
        for name, strategy in (("fixed", fixed(5.0)), ("event", event_driven(("sync_finished",), Backoff(5.0, 2.0, 60.0)))):
            r, ids = self.setup(readback_lag_s=40.0)
            calls = dict(r.adapter.calls)
            t0 = time.time()
            rep = self.scheduler(r, strategy).run(120.0)
            self.assertLess(time.time() - t0, 2.0)                       # simulated clock: no real sleeping
            self.assertEqual(sorted(rep.resolved), sorted(ids), name)
            self.assertEqual(rep.unresolved, [])
            self.assertTrue(all(e["status"] == CONFIRMED for e in r.store.effects()))
            self.assertEqual(r.gw.pending(), [])
            self.assertEqual(len(r.world.taps()), len(ids))              # the scheduler never dispatches
            taken = (r.adapter.calls["observe"] - calls["observe"]) + (r.adapter.calls["advance"] - calls["advance"])
            self.assertEqual(rep.screen_acquisitions, taken, name)       # every acquisition is counted
            self.assertEqual(rep.foreground_sessions, rep.wakeups)       # one app: one session per wake-up
            self.assertEqual(rep.max_batch, len(ids))                    # same-app effects are checked together
            self.assertEqual(rep.wakeups, rep.event_wakeups + rep.deadline_wakeups)
            reports[name] = rep
        self.assertLess(reports["event"].wakeups, reports["fixed"].wakeups)
        self.assertGreater(reports["event"].event_wakeups, 0)
        self.assertEqual(reports["fixed"].event_wakeups, 0)

    def test_unchanged_source_is_never_read_again(self):
        r, ids = self.setup(n=3, readback_lag_s=40.0)
        rep = self.scheduler(r, fixed(1.0)).run(120.0)
        self.assertEqual(sorted(rep.resolved), sorted(ids))
        self.assertGreater(rep.skipped_unchanged, 0)
        for eid in ids:
            by_action = {}
            for o in r.store.observations(eid, readings_only=True):
                by_action.setdefault(o["action"], []).append(o["app_epoch"])
            for action, tokens in by_action.items():
                self.assertTrue(all(a != b for a, b in zip(tokens, tokens[1:])), (action, tokens))
        # the same run without the token check reads more
        r2, _ = self.setup(n=3, readback_lag_s=40.0)
        rep2 = self.scheduler(r2, fixed(1.0), skip_unchanged=False).run(120.0)
        self.assertEqual(rep2.skipped_unchanged, 0)
        self.assertGreater(rep2.screen_acquisitions, rep.screen_acquisitions)
        self.assertEqual(sorted(rep2.resolved), sorted(e["effect_id"] for e in r2.store.effects()))

    def test_adapter_without_tokens_is_polled(self):
        r, ids = self.setup(n=1)
        r.adapter.state_token = lambda action, effect: None            # the adapter cannot say
        real_observe = r.adapter.observe

        def observe(action, effect):
            obs = real_observe(action, effect)
            obs.meta.pop("app_epoch", None)
            return obs
        r.adapter.observe = observe
        rep = self.scheduler(r, fixed(1.0)).run(60.0)
        self.assertEqual(rep.skipped_unchanged, 0)
        self.assertEqual(sorted(rep.resolved), ids)

    def test_a_raised_event_wakes_the_scheduler_before_its_deadline(self):
        """Connectivity is down; the harness raises connectivity_restored at t+20."""
        times = {}
        for name, strategy in (("event", event_driven(("connectivity_restored", "sync_finished"), Backoff(40.0, 1.0, 40.0))),
                               ("fixed", fixed(40.0))):
            r, ids = self.setup(n=2)
            r.world.set_connectivity(False)
            start, flipped = r.world.now(), []

            def sleep(dt, r=r, start=start, flipped=flipped):
                # the harness: restore connectivity at the first moment at or after t+20
                step = min(dt, max(0.0, start + 20.0 - r.world.now())) if not flipped else dt
                r.world.sleep(step)
                if not flipped and r.world.now() >= start + 20.0:
                    flipped.append(1)
                    r.world.set_connectivity(True)
                if dt - step > 0:
                    r.world.sleep(dt - step)
            sched = Scheduler(r.gw, r.policy(), strategy, clock=r.world.now, sleep=sleep, events=r.bus)
            rep = sched.run(200.0)
            self.assertEqual(sorted(rep.resolved), sorted(ids), name)
            times[name] = max(rep.resolved.values())
        self.assertLess(times["event"], times["fixed"])

    def test_events_of_another_app_do_not_wake(self):
        r, ids = self.setup(n=1)
        sched = self.scheduler(r, event_driven(("app_relaunched",), Backoff(50.0, 1.0, 50.0)))
        r.bus.raise_event("app_relaunched", app="some-other-app")       # before the run: ignored
        fired = []

        def sleep(dt):
            r.world.sleep(dt)
            if not fired and r.world.now() >= 1005:
                fired.append(1)
                sched.raise_event("app_relaunched", app="some-other-app")
        sched.sleep = sleep
        rep = sched.run(40.0)
        self.assertEqual((rep.wakeups, rep.checks), (0, 0))
        self.assertEqual(rep.unresolved, ids)

    def test_horizon_leaves_obligations_open_and_effects_pending(self):
        r, ids = self.setup(n=2, mode="applies_late", late_delay_s=10_000.0)
        rep = self.scheduler(r, fixed(10.0)).run(35.0)
        self.assertEqual((rep.resolved, sorted(rep.unresolved)), ({}, sorted(ids)))
        self.assertEqual(rep.wakeups, 3)
        self.assertLessEqual(rep.elapsed_s, 35.0 + 6.0)
        self.assertEqual(sorted(e["effect_id"] for e in r.gw.pending()), sorted(ids))
        self.assertEqual(len(r.store.obligations("open")), 2)
        done = [o["checks_done"] for o in r.store.obligations("open")]
        self.assertEqual(sum(done), rep.checks)
        self.assertTrue(all(2 <= d <= 3 for d in done), done)
        self.assertEqual(len(r.world.taps()), 2)

    def test_scheduler_does_not_tap_advance_at_every_check(self):
        r, ids = self.setup(n=1)
        r.world.set_connectivity(False)                                  # the sync cannot complete
        rep = self.scheduler(r, fixed(5.0)).run(60.0)
        self.assertEqual(r.world.truth("x")["sync_taps"], 1)             # max_advances = 1 per attempt
        self.assertEqual(r.gw.effect(ids[0])["status"], PENDING)
        self.assertGreater(rep.checks, 5)


if __name__ == "__main__":
    unittest.main()
