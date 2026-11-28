#!/usr/bin/env python3
"""Adapter variants for campaign2.py. adapter.py is unchanged.

  readback=False   the adapter declares no read-back route: the `remote` goal then has no evidence action at all
  refresh=True     adds `refresh_readback` (class refresh): 'Synchronize now' on the read-back account only. It
                   cannot upload the user's event, so it separates "the evidence view is refreshed" from
                   "the app continues its own upload" (`trigger_sync`, class advance).
"""
import time
from adapter import CalendarAdapter, ActionSpec


class CalendarAdapter2(CalendarAdapter):
    def __init__(self, rig, dump_dir=None, max_rows=6, use_tokens=False, readback=True, refresh=False):
        super().__init__(rig, dump_dir=dump_dir, max_rows=max_rows, use_tokens=use_tokens)
        self.readback, self.refresh = readback, refresh

    def actions(self, goal_scope):
        a = super().actions(goal_scope)
        if not self.readback:
            a = [x for x in a if x.name != "readback_view"]
        if self.refresh:
            a.append(ActionSpec("refresh_readback", "refresh", "", (), (), 4.0))
        return a

    def advance(self, action, effect):
        if action != "refresh_readback":
            return super().advance(action, effect)
        t = self.rig.refresh_readback()
        self.epoch += 1
        self.log.append(dict(call="refresh", action=action, ok=t is not None, t=time.time()))
        if t is None:
            raise RuntimeError("read-back refresh control not available")
