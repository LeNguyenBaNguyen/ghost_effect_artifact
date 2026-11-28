"""gx.events: named signals raised by an adapter or harness.

Examples: sync_finished, connectivity_restored, app_relaunched.  The bus is
thread-safe so a device harness can raise events from a watcher thread while
the policy interpreter or scheduler waits.  Waiting uses the injected clock and
sleep, so tests with a simulated clock never sleep for real.
"""
from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    seq: int
    name: str
    app: object = None
    data: tuple = ()


class EventBus:
    def __init__(self, keep: int = 4096):
        self._lock = threading.Lock()
        self._events = deque(maxlen=keep)
        self._seq = 0

    def raise_event(self, name: str, app=None, **data) -> int:
        with self._lock:
            self._seq += 1
            self._events.append(Event(self._seq, name, app, tuple(sorted(data.items()))))
            return self._seq

    def mark(self) -> int:
        """A position; `since(mark)` returns only events raised after it."""
        with self._lock:
            return self._seq

    def since(self, mark: int, names=None, app=None) -> list:
        with self._lock:
            events = [e for e in self._events if e.seq > mark]
        if names is not None:
            names = set(names)
            events = [e for e in events if e.name in names]
        if app is not None:
            events = [e for e in events if e.app is None or e.app == app]
        return events

    def wait_any(self, names, since: int, until: float, clock, sleep, quantum: float = 0.25, app=None) -> list:
        """Block (by the injected sleep) until an event in `names` raised after
        `since` exists or clock() >= until.  Returns the matching events, or []."""
        stuck = 0
        while True:
            hits = self.since(since, names, app) if names else []
            if hits:
                return hits
            now = clock()
            if now >= until:
                return []
            sleep(min(quantum, until - now) if names else until - now)
            if clock() <= now:
                stuck += 1
                if stuck > 100000:
                    raise RuntimeError("injected sleep does not advance the injected clock")
            else:
                stuck = 0
