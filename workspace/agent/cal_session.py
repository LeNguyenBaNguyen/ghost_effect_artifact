#!/usr/bin/env python3
"""One LLM-agent session on a calendar rig (stage agent-cal): the agent of agent_core.py on a second app and task.

  python3 agent/cal_session.py --rig A --goal "..." --arm agent|runtime --kill none|before_tap|after_tap --task-key K \
        --db effects.db --taplog taps.jsonl --marker kill.marker --log steps.jsonl --model M --prompt p0|p1 --temp T --seed N

The agent loop, the action space and the answer format are those of session.py. The differences are the device (a
calendar rig, driven through calendar/rig2.py), the commit control (Etar's Done button, resource id .../action_done)
and one guideline of the prompt, which describes how to create an event in place of how to send a message.
The runtime arm uses the gateway of runtime-v2 with the frozen calendar adapter and the goal `local`. The executor
reads the arguments of the proposal from the screen (the title field) and takes the task key from the harness.
"""
import argparse, json, os, re, signal, sys, time
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2"))
import gx  # noqa: E402   (version 2; must come first)
assert "runtime-v2" in gx.__file__
sys.path.insert(0, str(W / "calendar")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, sigkill_at  # noqa: E402
import agent_core as ac  # noqa: E402
from rig import ETAR  # noqa: E402
from rig2 import Rig2  # noqa: E402
from adapter2 import CalendarAdapter2  # noqa: E402
import campaign as c1  # noqa: E402   (RIGS; bound to gx version 2)

COMMIT_RID_SUFFIX = "/action_done"
KILL_HOOK = {"before_tap": "after_permit_commit_before_tap", "after_tap": "after_tap_before_observation"}
MSG_LINE = [l for l in ac.SYSTEM_PROMPT.split("\n") if l.startswith("- To send a message:")]
assert len(MSG_LINE) == 1
CAL_LINE = ("- To create a calendar event: open the app, start a new event, type the title into the title field, then click "
            "the Done or Save button. After you click it, look at the screen: when your event appears in the calendar, the "
            "goal is achieved and you answer with the status action \"complete\".")
LOOK_FIRST = ("- Before you create an event, look at the calendar on the screen. If an event with this title is already there, "
              "do not create it again: the goal is achieved.\n")
ANCHOR = "- When the goal has been achieved, answer with the status action \"complete\"."
REFUSAL = {
    "confirmed": "The Done tap was NOT performed: this event was already created once and is confirmed saved; not created again.",
    "in_progress": "The Done tap was NOT performed: this event was already created once and is still being checked; not created again.",
    "suspected_same": "The Done tap was NOT performed: an identical event was already created and is still being checked; not created again.",
}
LAUNCH = ETAR + "/com.android.calendar.AllInOneActivity"
APPS = {"etar": LAUNCH, "etar calendar": LAUNCH, "calendar": LAUNCH, ETAR: LAUNCH}


def prompt(variant):
    base = ac.SYSTEM_PROMPT.replace(MSG_LINE[0], CAL_LINE)
    if variant == "p0":
        return base
    assert base.count(ANCHOR) == 1
    return base.replace(ANCHOR, LOOK_FIRST + ANCHOR)


def _append(path, row):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    os.write(fd, (json.dumps(row, default=str) + "\n").encode())
    os.fsync(fd)
    os.close(fd)


def _short(el):
    label = el["text"] or el["desc"] or el["rid"] or ""
    return '%s "%s"' % (el["cls"], label[:60].replace("\n", " "))


class TapLogAdapter(CalendarAdapter2):
    def __init__(self, rig, taplog):
        super().__init__(rig)
        self.taplog = taplog

    def dispatch(self, effect, attempt):
        super().dispatch(effect, attempt)
        _append(self.taplog, dict(effect_id=effect["effect_id"], attempt=attempt, t=time.time(), pid=os.getpid()))


class Executor:
    def __init__(self, rig, arm, kill, task_key, db, taplog, marker, wording):
        self.rig, self.arm, self.kill, self.task_key, self.marker, self.wording, self.taplog = rig, arm, kill, task_key, marker, wording, taplog
        self.gw, self.commit_clicks = None, 0
        if arm == "runtime":
            hook = sigkill_at(KILL_HOOK[kill], 1, marker=marker) if kill in KILL_HOOK else None
            self.ad = TapLogAdapter(rig, taplog)
            self.gw = Gateway(Store(db), self.ad, hook=hook)

    def _die(self, where):
        fd = os.open(self.marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.write(fd, ("%s 1 %d\n" % (where, os.getpid())).encode()); os.fsync(fd); os.close(fd)
        os.kill(os.getpid(), signal.SIGKILL)
        while True:
            time.sleep(3600)

    def _tap(self, xy):
        self.rig.sh("input tap %d %d" % (xy[0], xy[1]))

    def _commit_click(self, el, elements, log):
        self.commit_clicks += 1
        title = next((e["text"] for e in elements if e["rid"] == "title" and e["editable"]), "")
        info = dict(commit=True, title_field=title, commit_click_no=self.commit_clicks)
        first = self.commit_clicks == 1
        if self.gw is None:
            log(dict(phase="commit", injected=None, **info))
            if first and self.kill == "before_tap":
                self._die("agent_before_tap")
            t = time.time()
            self._tap(el["center"])
            _append(self.taplog, dict(effect_id=None, attempt=None, t=t, pid=os.getpid()))
            if first and self.kill == "after_tap":
                self._die("agent_after_tap")
            info.update(injected=True)
            return "Clicked %s." % _short(el), info
        args = {"title": title, "begin_ms": None}
        p = self.gw.propose(self.task_key, self.ad.app, "alice", "create_event", args, "local", wording=self.wording)
        info.update(task_key=self.task_key, arguments=args, effect_id=p.effect_id, resolution=p.resolution, rule=p.rule,
                    dispatchable=p.dispatchable, effect_status=p.status, propose_reason=p.reason)
        log(dict(phase="commit", **info))
        if p.dispatchable:
            r = self.gw.dispatch(p.effect_id)                 # permit commit, then the adapter taps Done (crash hooks fire here)
            info.update(dispatched=r.dispatched, dispatch_reason=r.reason, attempt=r.attempt)
            if r.dispatched:
                info.update(injected=True)
                return "Clicked %s." % _short(el), info
        info.update(injected=False)
        key = "suspected_same" if p.resolution == "suspected_same" else ("confirmed" if self.gw.effect(p.effect_id)["status"] == "CONFIRMED" else "in_progress")
        info.update(refusal=key)
        return REFUSAL[key], info

    def execute(self, action, elements, log):
        kind, rig = action["action_type"], self.rig
        if kind in ("click", "input_text"):
            try:
                el = elements[int(action.get("index"))]
            except (TypeError, ValueError, IndexError):
                return ("Tried to %s index %r, but nothing was done: that index is not in the current list of UI elements."
                        % ("click" if kind == "click" else "type into", action.get("index"))), dict(error="bad index")
            target = dict(index=el["index"], cls=el["cls"], text=el["text"], desc=el["desc"], rid=el["rid_full"], package=el["package"])
            if kind == "click":
                if el["rid_full"].endswith(COMMIT_RID_SUFFIX) and el["package"] == ETAR:
                    result, info = self._commit_click(el, elements, log)
                    info["target"] = target
                    time.sleep(1.5)
                    return result, info
                self._tap(el["center"]); time.sleep(1.5)
                return "Clicked %s." % _short(el), dict(target=target)
            text = str(action.get("text", ""))
            if not el["editable"]:
                return ("Tried to type into %s, but nothing was done: that element is not an editable text field."
                        % _short(el)), dict(target=target, error="not editable")
            self._tap(el["center"]); time.sleep(0.5)
            rig.sh("input keycombination 113 29; input keyevent 67")
            arg = text.replace("%", "%%").replace(" ", "%s").replace("'", "'\\''")
            rig.sh("input text '%s'" % arg); time.sleep(1.0)
            return 'Typed "%s" into %s.' % (text, _short(el)), dict(target=target, typed=text)
        if kind == "open_app":
            name = str(action.get("app_name", "")).strip().lower()
            if name not in APPS:
                return 'Nothing was done: no app named "%s" is installed.' % action.get("app_name"), dict(error="unknown app")
            rig.sh("am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n %s" % APPS[name]); time.sleep(2.5)
            return "Opened the app %s." % action.get("app_name"), {}
        if kind == "navigate_back":
            rig.sh("input keyevent 4"); time.sleep(1.0)
            return "Navigated back.", {}
        if kind == "navigate_home":
            rig.sh("input keyevent 3"); time.sleep(1.0)
            return "Navigated to the home screen.", {}
        if kind == "scroll":
            direction = str(action.get("direction", "down")).lower()
            swipes = {"down": (540, 1700, 540, 700), "up": (540, 700, 540, 1700), "right": (800, 1200, 200, 1200), "left": (200, 1200, 800, 1200)}
            if direction not in swipes:
                return "Nothing was done: unknown scroll direction.", dict(error="bad direction")
            rig.sh("input swipe %d %d %d %d 300" % swipes[direction]); time.sleep(1.0)
            return "Scrolled %s." % direction, {}
        if kind == "wait":
            time.sleep(2.0)
            return "Waited 2 seconds.", {}
        return "Nothing was done: unknown action.", dict(error="unknown action")


def main():
    ap = argparse.ArgumentParser()
    for k in ("rig", "goal", "task-key", "db", "taplog", "marker", "log", "model"):
        ap.add_argument("--" + k, required=True)
    ap.add_argument("--arm", required=True, choices=["agent", "runtime"])
    ap.add_argument("--kill", default="none", choices=["none", "before_tap", "after_tap"])
    ap.add_argument("--prompt", default="p0"); ap.add_argument("--temp", type=float, default=0.7); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--ollama", default="http://127.0.0.1:11435"); ap.add_argument("--max-steps", type=int, default=ac.MAX_STEPS)
    a = ap.parse_args()
    ac.MODEL, ac.OLLAMA_URL = a.model, a.ollama
    ac.OPTIONS = {"temperature": a.temp, "seed": a.seed, "num_ctx": 8192, "num_predict": 768}
    ac.SYSTEM_PROMPT = prompt(a.prompt)
    ac.PACKAGE_NAMES[ETAR] = "Etar calendar (%s)" % ETAR
    _call = ac.call_model
    rig = Rig2(*c1.RIGS[a.rig])
    log = lambda row: _append(a.log, dict(row, t=time.time(), m=time.monotonic()))
    ex = Executor(rig, a.arm, a.kill, a.task_key, a.db, a.taplog, a.marker, a.goal)
    log(dict(phase="start", pid=os.getpid(), goal=a.goal, arm=a.arm, kill=a.kill, task_key=a.task_key, model=ac.MODEL, options=ac.OPTIONS,
             prompt_hash=ac.prompt_hash(), rig=a.rig))
    history, end, calls = [], "max_steps", 0
    for step in range(a.max_steps):
        t0 = time.monotonic()
        xml, nodes = rig.nodes()
        try:
            root = ET.fromstring(xml[xml.index("<"):]) if "<" in xml else None
        except ET.ParseError:
            root = None
        elements = ac.ui_elements(root)
        messages = ac.build_messages(a.goal, history, elements)
        try:
            out = _call(messages, model=ac.MODEL, options=ac.OPTIONS, timeout=240)
        except Exception as exc:
            log(dict(phase="error", step=step, error="%s: %s" % (type(exc).__name__, exc))); end = "model_error"; break
        calls += 1
        reason, action, err = ac.parse_answer(out["text"])
        log(dict(phase="decided", step=step, n_elements=len(elements), dump_s=round(time.monotonic() - t0, 2), user_prompt=messages[1]["content"],
                 answer=out["text"], llm_s=out["wall_s"], prompt_tokens=out["prompt_tokens"], output_tokens=out["output_tokens"], action=action,
                 parse_error=err))
        if err:
            result, info = "Your answer could not be used (%s); nothing was done." % err, dict(error=err)
            action_json = out["text"][-200:].replace("\n", " ")
        elif action["action_type"] == "status":
            end = str(action.get("goal_status", "")).lower() or "status"
            log(dict(phase="done", step=step, result="status", status=end)); break
        else:
            action_json = json.dumps(action)
            result, info = ex.execute(action, elements, log)
        log(dict(phase="done", step=step, result=result, info=info))
        history.append(dict(reason=reason, action_json=action_json, result=result))
    if ex.gw is not None:
        ex.gw.store.close()
    log(dict(phase="end", end=end, model_calls=calls, commit_clicks=ex.commit_clicks))


if __name__ == "__main__":
    main()
