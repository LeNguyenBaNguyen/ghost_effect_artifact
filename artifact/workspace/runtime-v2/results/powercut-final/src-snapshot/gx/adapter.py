"""gx.adapter: the interface a device adapter implements.

The three shapes below (ActionSpec, Observation, Adapter) are the contract with
the device code and are kept exactly as agreed.  Everything else in this module
is a helper the runtime uses on top of them.

Effect dictionaries handed to an adapter contain at least:

    effect_id / logical_id   runtime-owned identifier of the logical effect
    task_key, app, account, operation, slot
    arguments                the arguments as first proposed (a dict)
    arguments_normalised     adapter.normalise(operation, arguments) at preparation
    goal_scope               the goal recorded at preparation (never changes)
    contract_version, status, attempt (current attempt number)

Optional adapter extension (duck-typed, not part of the Protocol):

    def state_token(self, action: str, effect: dict) -> object: ...
        A cheap token (no screen acquisition) that changes whenever the source
        behind `action` may have changed, or None when the adapter cannot say.
        The scheduler skips a reading whose token equals the token recorded
        with the previous reading of that action.
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

EFFECT_CLASSES = ("expose", "refresh", "advance", "create", "unknown")
ORIGINS = ("local", "pending", "remote")


@dataclass(frozen=True)
class ActionSpec:
    name: str            # e.g. "search_view", "trigger_sync", "readback_view"
    effect_class: str    # expose | refresh | advance | create | unknown
    origin: str          # local | pending | remote   (what kind of state the reading reflects; "" for advance)
    bears_on: tuple      # goal scopes this reading can bear on, e.g. ("local",) or ("remote",)
    shares_source_with: tuple = ()   # other action names reading the same underlying state
    cost_s: float = 0.0


@dataclass
class Observation:
    action: str
    value: object        # 1 present, 0 absent, None unavailable
    origin: str
    captured_at: float
    meta: dict


@runtime_checkable
class Adapter(Protocol):
    app: str
    goal_scopes: tuple

    def normalise(self, operation: str, arguments: dict) -> str: ...
    def actions(self, goal_scope: str) -> list[ActionSpec]: ...
    def observe(self, action: str, effect: dict) -> Observation: ...
    def advance(self, action: str, effect: dict) -> None: ...      # "advance"/"refresh" actions
    def native_pending(self, effect: dict) -> object: ...          # True/False/None: does the app hold the original operation as pending
    def dispatch(self, effect: dict, attempt: int) -> None: ...     # the commit tap; called only by the gateway


# --------------------------------------------------------------------------
# Helpers used by the runtime
# --------------------------------------------------------------------------

def source_groups(specs) -> dict:
    """Map each action name to a canonical shared-source group id.

    Two actions are in one group when either names the other in
    `shares_source_with` (closed transitively).  Readings in one group count
    once.  The group id is the sorted member names joined by "|".
    """
    parent: dict = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for spec in specs:
        find(spec.name)
        for other in spec.shares_source_with:
            a, b = find(spec.name), find(other)
            if a != b:
                parent[max(a, b)] = min(a, b)
    members: dict = {}
    for name in list(parent):
        members.setdefault(find(name), []).append(name)
    return {name: "|".join(sorted(members[find(name)])) for name in parent}


_WS = re.compile(r"\s+")


def _norm_text(value) -> str:
    text = str(value).lower()
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith("P"))
    return _WS.sub(" ", text).strip()


def _norm_value(value):
    if isinstance(value, dict):
        return {str(k): _norm_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_norm_value(v) for v in value]          # order is kept on purpose
    return _norm_text(value)


def default_normalise(operation: str, arguments: dict) -> str:
    """The simple default normaliser: lowercase, collapse whitespace, strip punctuation.

    Applied to every scalar value; keys are sorted; list order is preserved, so
    reordered recipients are NOT equated.  This is deliberately naive: its
    error is measured by identity_eval.py, not assumed to be zero.
    """
    return json.dumps(_norm_value(arguments), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
