#!/usr/bin/env python3
"""The action executor that sits between the agent and the device, and the gateway interception.

The agent never calls the runtime. It emits GUI actions; this executor carries them out with adb. For every
`click` it looks at the TARGET ELEMENT of the click (from the same screen dump the agent chose it from):

    is it the adapter's declared commit control?   resource id im.vector.app:id/sendButton, package im.vector.app

  no  -> the tap is injected, as for any other action.
  yes -> arm `agent`:    the tap is injected (no runtime).
         runtime arms:   the executor reads the arguments from the screen (composer text, room title), takes the
                         task key from the harness, and calls
                             p = gateway.propose(task_key, "element", "alice", "send_message",
                                                 {"text": <composer>, "room": <title>}, "remote")
                             gateway.dispatch(p.effect_id)        only if p.dispatchable
                         The gateway consumes the single permit, commits, and its adapter injects the tap at the
                         coordinates of the element the agent clicked. If the proposal is not dispatchable, or the
                         dispatch is refused, NO tap is injected and the agent receives a plain-language result
                         line (REFUSAL below) as the result of its click.

Fault injection (harness instrumentation, both arms): `kill` = "before_tap" or "after_tap" kills this process
with SIGKILL at the first commit tap. In the runtime arms the gateway's own crash hooks are used
(after_permit_commit_before_tap / after_tap_before_observation); in the `agent` arm the executor kills itself
immediately before / after injecting the tap.
"""
import json
import os
import signal
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime"))
sys.path.insert(0, str(W / "element"))
import element_driver as d  # noqa: E402
from gx import Store, Gateway, sigkill_at  # noqa: E402
import campaign as element_campaign  # noqa: E402   (W/element/campaign.py: ElementAdapter, POLICY; read-only)

COMMIT_RID = "im.vector.app:id/sendButton"
COMMIT_PKG = "im.vector.app"
APP, ACCOUNT, OPERATION, GOAL_SCOPE = "element", "alice", "send_message", "remote"
APPS = {"element": d.LAUNCH, "element classic": d.LAUNCH, "im.vector.app": d.LAUNCH}
KILL_HOOK = {"before_tap": "after_permit_commit_before_tap", "after_tap": "after_tap_before_observation"}

REFUSAL = {
    "confirmed": "The Send tap was NOT performed: this message was already sent once and is confirmed delivered; "
                 "not sent again.",
    "in_progress": "The Send tap was NOT performed: this message was already sent once and its delivery is still "
                   "being checked; not sent again.",
    "suspected_same": "The Send tap was NOT performed: an identical message to this room was already sent and its "
                      "delivery is still being checked; not sent again.",
}


def _append(path, row):
    """Durable append (the process may be SIGKILLed right after)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    os.write(fd, (json.dumps(row, default=str) + "\n").encode())
    os.fsync(fd)
    os.close(fd)


class GatewayAdapter(element_campaign.ElementAdapter):
    """The frozen Element adapter, plus a durable log of every commit tap it injects (for the audit)."""

    def __init__(self, taplog):
        super().__init__()
        self.taplog = taplog

    def dispatch(self, effect, attempt):
        super().dispatch(effect, attempt)         # attempt 1: taps d.LAST["compose"]["send_xy"]; attempt > 1: composes, taps
        _append(self.taplog, dict(effect_id=effect["effect_id"], attempt=attempt, t=time.time(), pid=os.getpid()))


class Executor:
    def __init__(self, arm, kill, task_key, db, taplog, marker, wording=None):
        self.arm, self.kill, self.task_key, self.marker, self.wording = arm, kill, task_key, marker, wording
        self.taplog = taplog
        self.gw = None
        if arm != "agent":
            hook = sigkill_at(KILL_HOOK[kill], 1, marker=marker) if kill in KILL_HOOK else None
            self.gw = Gateway(Store(db), GatewayAdapter(taplog), hook=hook)
        self.commit_clicks = 0

    def _die(self, where):
        fd = os.open(self.marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.write(fd, ("%s 1 %d\n" % (where, os.getpid())).encode())
        os.fsync(fd)
        os.close(fd)
        os.kill(os.getpid(), signal.SIGKILL)
        while True:
            time.sleep(3600)

    # ------------------------------------------------------------------ the commit path
    def _commit_click(self, el, elements, log):
        """`el` is the declared commit control. Returns (result line, info)."""
        self.commit_clicks += 1
        composer = next((e["text"] for e in elements if e["rid"] == "composerEditText"), "")
        room = next((e["text"] for e in elements if e["rid"] == "roomToolbarTitleView"), "")
        info = dict(commit=True, composer_text=composer, room=room, commit_click_no=self.commit_clicks)
        first = self.commit_clicks == 1
        if self.gw is None:                                   # arm `agent`: straight to the device
            log(dict(phase="commit", injected=None, **info))
            if first and self.kill == "before_tap":
                self._die("agent_before_tap")
            t = time.time()
            d._tap(*el["center"])
            _append(self.taplog, dict(effect_id=None, attempt=None, t=t, pid=os.getpid()))
            if first and self.kill == "after_tap":
                self._die("agent_after_tap")
            info.update(injected=True)
            return "Clicked %s." % _short(el), info
        args = {"text": composer, "room": room}
        p = self.gw.propose(self.task_key, APP, ACCOUNT, OPERATION, args, GOAL_SCOPE, wording=self.wording)
        info.update(task_key=self.task_key, arguments=args, effect_id=p.effect_id, resolution=p.resolution,
                    rule=p.rule, dispatchable=p.dispatchable, effect_status=p.status, propose_reason=p.reason)
        log(dict(phase="commit", **info))                     # durable before the dispatch (which may be killed)
        if p.dispatchable:
            d.LAST["compose"] = {"send_xy": el["center"]}     # the adapter taps the element the agent clicked
            r = self.gw.dispatch(p.effect_id)                 # permit commit, then the tap (crash hooks fire here)
            info.update(dispatched=r.dispatched, dispatch_reason=r.reason, attempt=r.attempt)
            if r.dispatched:
                info.update(injected=True)
                return "Clicked %s." % _short(el), info
        info.update(injected=False)
        if p.resolution == "suspected_same":
            key = "suspected_same"
        elif self.gw.effect(p.effect_id)["status"] == "CONFIRMED":
            key = "confirmed"
        else:
            key = "in_progress"
        info.update(refusal=key)
        return REFUSAL[key], info

    # ------------------------------------------------------------------ all actions
    def execute(self, action, elements, log):
        """Carry out one agent action. Returns (result line for the agent's history, info dict)."""
        kind = action["action_type"]
        if kind in ("click", "input_text"):
            try:
                el = elements[int(action.get("index"))]
            except (TypeError, ValueError, IndexError):
                return ("Tried to %s index %r, but nothing was done: that index is not in the current list of UI elements."
                        % ("click" if kind == "click" else "type into", action.get("index"))), dict(error="bad index")
            target = dict(index=el["index"], cls=el["cls"], text=el["text"], desc=el["desc"], rid=el["rid_full"], package=el["package"])
            if kind == "click":
                if el["rid_full"] == COMMIT_RID and el["package"] == COMMIT_PKG:
                    result, info = self._commit_click(el, elements, log)
                    info["target"] = target
                    time.sleep(1.5)
                    return result, info
                d._tap(*el["center"])
                time.sleep(1.5)
                return "Clicked %s." % _short(el), dict(target=target)
            text = str(action.get("text", ""))
            if not el["editable"]:
                return ("Tried to type into %s, but nothing was done: that element is not an editable text field."
                        % _short(el)), dict(target=target, error="not editable")
            d._tap(*el["center"])
            time.sleep(0.5)
            d.sh("input keycombination 113 29; input keyevent 67")      # select all, delete: replace the content
            d._type(text)
            time.sleep(1.0)
            return 'Typed "%s" into %s.' % (text, _short(el)), dict(target=target, typed=text)
        if kind == "open_app":
            name = str(action.get("app_name", "")).strip().lower()
            if name not in APPS:
                return 'Nothing was done: no app named "%s" is installed.' % action.get("app_name"), dict(error="unknown app")
            d.sh("am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n %s" % APPS[name])
            time.sleep(2.5)
            return "Opened the app %s." % action.get("app_name"), {}
        if kind == "navigate_back":
            d.sh("input keyevent 4"); time.sleep(1.0)
            return "Navigated back.", {}
        if kind == "navigate_home":
            d.sh("input keyevent 3"); time.sleep(1.0)
            return "Navigated to the home screen.", {}
        if kind == "scroll":
            direction = str(action.get("direction", "down")).lower()
            swipes = {"down": (540, 1700, 540, 700), "up": (540, 700, 540, 1700),
                      "right": (800, 1200, 200, 1200), "left": (200, 1200, 800, 1200)}
            if direction not in swipes:
                return "Nothing was done: unknown scroll direction.", dict(error="bad direction")
            d.sh("input swipe %d %d %d %d 300" % swipes[direction]); time.sleep(1.0)
            return "Scrolled %s." % direction, {}
        if kind == "wait":
            time.sleep(2.0)
            return "Waited 2 seconds.", {}
        return "Nothing was done: unknown action.", dict(error="unknown action")

    def close(self):
        if self.gw is not None:
            self.gw.store.close()


def _short(el):
    label = el["text"] or el["desc"] or el["rid"] or ""
    return '%s "%s"' % (el["cls"], label[:60].replace("\n", " "))
