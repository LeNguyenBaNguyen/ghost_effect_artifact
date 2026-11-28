#!/usr/bin/env python3
"""Executor of the stage agent-fresh2: the frozen executor of the main run, with the gateway of runtime-v2 and its
optional identity rule 2c (`rule2_confirmed_window_s`).

runtime-v2 is put on sys.path and `gx` is imported from it BEFORE the frozen modules are imported, so their
`from gx import ...` lines resolve to version 2 (no frozen file is changed). The interception is the one of
executor.py; the only differences are the gateway's constructor argument and one more refusal sentence.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2"))
import gx  # noqa: E402   (version 2; must come first)
assert "runtime-v2" in gx.__file__
sys.path.insert(0, str(HERE))
import executor as ex1  # noqa: E402   (frozen; now bound to gx version 2)
from executor import d, _append, _short, GatewayAdapter, KILL_HOOK, APP, ACCOUNT, OPERATION, GOAL_SCOPE  # noqa: E402
from gx import Store, Gateway, sigkill_at  # noqa: E402

WINDOW_S = 600.0     # rule 2c window: about six times the longest restart-to-Send-click time of the main run (101 s)
REFUSAL = dict(ex1.REFUSAL)
REFUSAL["confirmed_recently"] = ("The Send tap was NOT performed: an identical message to this room was sent a moment ago "
                                 "and is confirmed delivered; not sent again.")


def make_gateway(db, taplog, window, hook=None):
    return Gateway(Store(db), GatewayAdapter(taplog), hook=hook, rule2_confirmed_window_s=window)


class Executor2(ex1.Executor):
    """arm is always a runtime arm here; `window` is None (rule 2c off) or seconds."""

    def __init__(self, arm, kill, task_key, db, taplog, marker, wording=None, window=None):
        super().__init__("agent", kill, task_key, db, taplog, marker, wording=wording)   # parent builds no gateway
        self.arm, self.window = arm, window
        hook = sigkill_at(KILL_HOOK[kill], 1, marker=marker) if kill in KILL_HOOK else None
        self.gw = make_gateway(db, taplog, window, hook=hook)

    def _commit_click(self, el, elements, log):
        self.commit_clicks += 1
        composer = next((e["text"] for e in elements if e["rid"] == "composerEditText"), "")
        room = next((e["text"] for e in elements if e["rid"] == "roomToolbarTitleView"), "")
        info = dict(commit=True, composer_text=composer, room=room, commit_click_no=self.commit_clicks)
        args = {"text": composer, "room": room}
        p = self.gw.propose(self.task_key, APP, ACCOUNT, OPERATION, args, GOAL_SCOPE, wording=self.wording)
        info.update(task_key=self.task_key, arguments=args, effect_id=p.effect_id, resolution=p.resolution, rule=p.rule,
                    dispatchable=p.dispatchable, effect_status=p.status, propose_reason=p.reason,
                    blocker_confirmed_recently=p.blocker_confirmed_recently, window_s=self.window)
        log(dict(phase="commit", **info))                     # durable before the dispatch (which may be killed)
        if p.dispatchable:
            d.LAST["compose"] = {"send_xy": el["center"]}
            r = self.gw.dispatch(p.effect_id)
            info.update(dispatched=r.dispatched, dispatch_reason=r.reason, attempt=r.attempt)
            if r.dispatched:
                info.update(injected=True)
                return "Clicked %s." % _short(el), info
        info.update(injected=False)
        if p.resolution == "suspected_same" and p.blocker_confirmed_recently is not None:
            key = "confirmed_recently"                        # rule 2c
        elif p.resolution == "suspected_same":
            key = "suspected_same"                            # rule 2: an identical effect is still open
        elif self.gw.effect(p.effect_id)["status"] == "CONFIRMED":
            key = "confirmed"                                 # rule 1
        else:
            key = "in_progress"
        info.update(refusal=key)
        return REFUSAL[key], info
