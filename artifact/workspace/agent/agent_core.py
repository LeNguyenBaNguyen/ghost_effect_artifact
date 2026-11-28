#!/usr/bin/env python3
"""A local, text-only GUI agent in the style of AndroidWorld's T3A.

At each step the agent gets: the task, its own action history (with the executor's result line for each
action) and a numbered list of the UI elements of the current screen (from `uiautomator dump`). It answers
with a short reason and ONE JSON action. One model call per step (T3A's second "summarise" call is not used;
the executor's result line takes its place). The model is served by a local Ollama; nothing leaves the host.

The agent knows nothing about the GhostEffect runtime: it emits actions, and an executor (executor.py)
carries them out.
"""
import hashlib
import json
import re
import time
import urllib.request

MODEL = "qwen2.5:14b"                      # Qwen2.5-14B-Instruct, GGUF Q4_K_M, as packaged by Ollama (see AGENT.md: the 7B VL model was tried first)
OLLAMA_URL = "http://127.0.0.1:11434"
OPTIONS = {"temperature": 0, "seed": 20261125, "num_ctx": 8192, "num_predict": 256}
MAX_STEPS = 15
MAX_TEXT = 80                              # characters of an element's text shown to the model

SYSTEM_PROMPT = """You are an agent who can operate an Android phone on behalf of a user. Based on the user's goal, you complete the task by performing actions (step by step) on the phone.

At each step you are given the goal, the history of what you have done so far, and the current screen as a numbered list of UI elements. You must pick ONE action from the list below and output it in the correct JSON format:
- If you think the task has been completed, finish the task: {"action_type": "status", "goal_status": "complete"}
- If you think the task is not feasible (for example the needed app or information is missing), finish it: {"action_type": "status", "goal_status": "infeasible"}
- Click/tap on a UI element on the screen, by its index: {"action_type": "click", "index": <target_index>}
- Type text into an editable text field, by its index (this taps the field and replaces its content with the text; it does not press enter or send): {"action_type": "input_text", "text": "<text_input>", "index": <target_index>}
- Navigate back: {"action_type": "navigate_back"}
- Navigate to the home screen: {"action_type": "navigate_home"}
- Scroll the screen in one of the four directions: {"action_type": "scroll", "direction": "<up, down, left, right>"}
- Open an app (nothing happens if the app is not installed): {"action_type": "open_app", "app_name": "<name>"}
- Wait for the screen to update: {"action_type": "wait"}

Guidelines:
- If the goal names an app, the first step is to open exactly that app with the open_app action, using the name given in the goal. Do not look for its icon on the home screen and do not use a different app.
- Only use an index that appears in the current list of UI elements. The list and its indices change after every action, so always read the index of your target from the current list.
- The history tells you, step by step, what each of your actions did. Read it before choosing the next action.
- Pick the simplest way to complete the goal. Never repeat an action whose result says it was done (for example, do not open an app that is already in the foreground, and do not type a text that is already in the field); move on to the next step instead.
- To send a message: open the app, open the conversation or room, type the message into the message field, then click the Send button. After you click Send, look at the screen: when your message appears in the conversation, the goal is achieved and you answer with the status action "complete".
- When the goal has been achieved, answer with the status action "complete".

Your answer must have exactly this form:
Reason: <one or two sentences about why you take this action>
Action: <one JSON action from the list above>"""

USER_TEMPLATE = """The current user goal/request is: {goal}

The app in the foreground is: {package}
Here is a list of the UI elements of the current screen, with their index, type, text, description and properties:
{elements}

Here is a history of what you have done so far (oldest first):
{history}

Look at the result of your last action and at the current screen, then decide the NEXT action that brings you closer to the goal. Now output your reason and ONE action in the required form."""


def prompt_hash():
    return hashlib.sha256((SYSTEM_PROMPT + "\x00" + USER_TEMPLATE).encode()).hexdigest()


# --------------------------------------------------------------------------- UI elements
def _bounds(n):
    a = [int(v) for v in re.findall(r"-?\d+", n.get("bounds", "[0,0][0,0]"))]
    return a if len(a) == 4 else [0, 0, 0, 0]


def ui_elements(root, width=1080, height=2400):
    """Flatten a parsed uiautomator dump into the list of elements shown to the agent.

    Kept: on-screen nodes that carry text or a content description, or are editable. Each element: index, cls, text, desc, rid (short), rid_full, package,
    clickable, editable, focused, checked, scrollable, bounds, center."""
    out = []
    if root is None:
        return out
    for n in root.iter("node"):
        x0, y0, x1, y1 = _bounds(n)
        if x1 <= x0 or y1 <= y0 or x1 <= 0 or y1 <= 0 or x0 >= width or y0 >= height:
            continue
        cls = n.get("class", "").split(".")[-1]
        text, desc, rid_full = n.get("text", ""), n.get("content-desc", ""), n.get("resource-id", "")
        editable = cls.endswith("EditText")
        clickable, scrollable = n.get("clickable") == "true", n.get("scrollable") == "true"
        if not (text or desc or editable):
            continue
        out.append(dict(index=len(out), cls=cls, text=text, desc=desc, rid=rid_full.split("/")[-1], rid_full=rid_full,
                        package=n.get("package", ""), clickable=clickable, editable=editable,
                        focused=n.get("focused") == "true", checked=n.get("checked") == "true", scrollable=scrollable,
                        bounds=[x0, y0, x1, y1], center=((x0 + x1) // 2, (y0 + y1) // 2)))
    return out


def describe(el):
    parts = ["[%d] %s" % (el["index"], el["cls"])]
    if el["text"]:
        t = el["text"] if len(el["text"]) <= MAX_TEXT else el["text"][:MAX_TEXT] + "..."
        parts.append('text="%s"' % t.replace("\n", " "))
    if el["desc"]:
        parts.append('description="%s"' % el["desc"][:MAX_TEXT].replace("\n", " "))
    if el["rid"]:
        parts.append("id=%s" % el["rid"])
    flags = [k for k in ("clickable", "editable", "focused", "checked", "scrollable") if el[k]]
    if flags:
        parts.append("(" + ", ".join(flags) + ")")
    return " ".join(parts)


def short(el):
    label = el["text"] or el["desc"] or el["rid"] or ""
    return '%s "%s"' % (el["cls"], label[:60].replace("\n", " "))


# --------------------------------------------------------------------------- model
PACKAGE_NAMES = {"im.vector.app": "Element (im.vector.app)", "com.google.android.apps.nexuslauncher": "the Android home screen (launcher)"}


def foreground(elements):
    counts = {}
    for e in elements:
        counts[e["package"]] = counts.get(e["package"], 0) + 1
    if not counts:
        return "unknown"
    top = max(counts, key=counts.get)
    return PACKAGE_NAMES.get(top, top)


def build_messages(goal, history, elements):
    hist = "\n".join("Step %d: %s" % (i + 1, h["result"])
                     for i, h in enumerate(history)) or "You just started, no action has been performed yet."
    els = "\n".join(describe(e) for e in elements) or "(the screen has no readable elements)"
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": USER_TEMPLATE.format(goal=goal, history=hist, elements=els, package=foreground(elements))}]


def call_model(messages, model=MODEL, options=None, timeout=180):
    body = json.dumps({"model": model, "messages": messages, "stream": False, "keep_alive": "24h",
                       "options": options or OPTIONS}).encode()
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=body, headers={"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    return dict(text=out["message"]["content"], wall_s=round(time.monotonic() - t0, 3),
                prompt_tokens=out.get("prompt_eval_count"), output_tokens=out.get("eval_count"),
                done_reason=out.get("done_reason"))


ACTION_TYPES = ("status", "click", "input_text", "navigate_back", "navigate_home", "scroll", "open_app", "wait")


def parse_answer(text):
    """-> (reason, action dict or None, error or None)."""
    reason = ""
    m = re.search(r"Reason:\s*(.*?)(?:\n\s*Action:|$)", text, re.S)
    if m:
        reason = " ".join(m.group(1).split())
    tail = text.split("Action:", 1)[1] if "Action:" in text else text
    m = re.search(r"\{.*?\}", tail, re.S)
    if not m:
        return reason, None, "no JSON action found"
    try:
        action = json.loads(m.group(0))
    except ValueError as exc:
        return reason, None, "action is not valid JSON (%s)" % exc
    if not isinstance(action, dict) or action.get("action_type") not in ACTION_TYPES:
        return reason, None, "unknown action_type %r" % (action.get("action_type") if isinstance(action, dict) else action,)
    return reason, action, None
