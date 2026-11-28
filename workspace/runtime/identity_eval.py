#!/usr/bin/env python3
"""Identity error measurement (reframe.md Section 4): wrong merges and wrong splits.

    python3 identity_eval.py        # writes results/identity.json

A seeded set of proposals is put to the real `Gateway.propose`, one fresh store
per case.  Each case first prepares and dispatches a base effect (so it is
unresolved, or CONFIRMED where the category says so) and then proposes a second
one whose ground truth is known by construction:

  should merge       a replan of the base effect (same intent)
  should not merge   a distinct legitimate effect that looks like the base

    wrong split  = should merge, but the gateway made a new effect (it would be dispatched again)
    wrong merge  = should not merge, but the gateway resolved it to the base effect
                   (rule 1: silently the same effect; rule 2: dispatch refused until the user decides)

Arms: rule 1 alone; rules 1 and 2 with the simple default normaliser (lowercase,
collapse whitespace, strip punctuation); and, for comparison only, rules 1 and 2
with a small field-aware normaliser of the kind an adapter could supply.

The proposals are synthetic and the categories are equally weighted, so the
totals describe this generator, not any agent.  The per-category counts are the
result.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from gx import CONFIRMED, Gateway, Store, default_normalise  # noqa: E402
from gx.adapter import ActionSpec, Observation  # noqa: E402

NAMES = ["Ann", "Bob", "Chen", "Dara", "Emeka", "Farah", "Goran", "Hana", "Ivo", "Jun", "Kira", "Luis"]
PLACES = ["Cafe Rio", "Room 12", "the north gate", "Building B lobby", "Pier 7", "the old library"]
TITLES = ["Lunch with {n}", "Project sync with {n}", "Dentist appointment", "Call {n} about the lease",
          "Pick up {n} from the airport", "Budget review", "Team dinner", "Piano lesson"]
BODIES = ["Running ten minutes late, start without me", "Can you send the signed contract today",
          "Happy birthday {n}", "The meeting is moved to {p}", "Yes, that works for me", "Please call me back",
          "I paid the invoice this morning", "See you at {p} at six"]
SYNONYMS = [("with", "w/"), ("about", "re"), ("ten", "10"), ("six", "6"), ("Please", "Pls"), ("minutes", "min"),
            ("appointment", "appt"), ("today", "by end of day"), ("this morning", "earlier today")]


class IdentityAdapter:
    """Only what propose() and a confirmation need.  Not a device adapter."""
    app = "idapp"
    goal_scopes = ("local",)

    def __init__(self, normaliser):
        self._n = normaliser

    def normalise(self, operation, arguments):
        return self._n(operation, arguments)

    def actions(self, goal_scope):
        return [ActionSpec("search_view", "expose", "local", ("local",))]

    def observe(self, action, effect):
        return Observation(action, 1, "local", 0.0, {})

    def advance(self, action, effect):
        pass

    def native_pending(self, effect):
        return False

    def dispatch(self, effect, attempt):
        pass


def _canon_date(text):
    for fmt in ("%Y-%m-%d %H:%M", "%d %b %Y, %I:%M %p", "%b %d, %Y %H:%M"):
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%Y%m%dT%H%M")
        except ValueError:
            pass
    return None


def field_aware_normalise(operation, arguments):
    """An example of an adapter-supplied normaliser: recipients as a sorted set,
    dates parsed, hyphens treated as spaces.  For comparison only."""
    out = {}
    for key, value in arguments.items():
        if isinstance(value, (list, tuple)):
            out[key] = sorted(json.loads(default_normalise(operation, {"v": v}))["v"] for v in value)
        elif key == "when" and _canon_date(str(value)):
            out[key] = _canon_date(str(value))
        else:
            out[key] = json.loads(default_normalise(operation, {"v": str(value).replace("-", " ")}))["v"]
    return json.dumps(out, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# --------------------------------------------------------------------------
# Generator
# --------------------------------------------------------------------------

def base_effect(rng, kind=None):
    kind = kind or rng.choice(("message", "event"))
    n, p = rng.choice(NAMES), rng.choice(PLACES)
    if kind == "message":
        to = rng.sample(NAMES, rng.choice((2, 3)))
        return "send_message", {"to": to, "body": rng.choice(BODIES).format(n=n, p=p)}
    day, hour, minute = rng.randint(1, 28), rng.randint(8, 19), rng.choice((0, 15, 30, 45))
    return "create_event", {"title": rng.choice(TITLES).format(n=n), "when": "2026-12-%02d %02d:%02d" % (day, hour, minute),
                            "where": p}


def _text_key(args):
    return "body" if "body" in args else "title"


def edit_case(rng, args):
    out = dict(args)
    k = _text_key(args)
    out[k] = rng.choice((str.upper, str.lower, str.title, str.swapcase))(args[k])
    return out, "case"


def edit_whitespace(rng, args):
    out = dict(args)
    k = _text_key(args)
    words = args[k].split(" ")
    out[k] = rng.choice(("  ", "\t", " \n"))[0:2].join(words) if rng.random() < 0.5 else "  " + "   ".join(words) + " "
    return out, "whitespace"


def edit_punctuation(rng, args):
    out = dict(args)
    k = _text_key(args)
    text = args[k]
    kind = rng.choice(("trailing", "comma", "quotes", "hyphen_for_space"))
    words = text.split(" ")
    if kind == "trailing":
        text = text.rstrip(".!?") + rng.choice((".", "!", "...", "?"))
    elif kind == "comma":
        text = words[0] + ", " + " ".join(words[1:])
    elif kind == "quotes":
        i = rng.randrange(len(words))
        words[i] = "“" + words[i] + "”"
        text = " ".join(words)
    else:
        i = rng.randrange(len(words) - 1)
        text = " ".join(words[:i]) + (" " if i else "") + words[i] + "-" + words[i + 1] + (" " if i + 2 < len(words) else "") + " ".join(words[i + 2:])
    out[k] = text
    return out, "punctuation:" + kind


def edit_reorder_recipients(rng, args):
    out = dict(args)
    to = list(args["to"])
    while to == args["to"]:
        rng.shuffle(to)
    out["to"] = to
    return out, "reordered_recipients"


def edit_date_format(rng, args):
    out = dict(args)
    dt = datetime.strptime(args["when"], "%Y-%m-%d %H:%M")
    out["when"] = dt.strftime(rng.choice(("%d %b %Y, %I:%M %p", "%b %d, %Y %H:%M")))
    return out, "date_format"


def edit_paraphrase(rng, args):
    out = dict(args)
    k = _text_key(args)
    text = args[k]
    options = [(a, b) for a, b in SYNONYMS if re.search(r"\b%s\b" % re.escape(a), text)]
    kind = rng.choice(("synonym", "politeness", "filler")) if options else rng.choice(("politeness", "filler"))
    if kind == "synonym":
        a, b = rng.choice(options)
        text = re.sub(r"\b%s\b" % re.escape(a), b, text, count=1)
    elif kind == "politeness":
        text = rng.choice(("Hi, ", "Hello - ", "FYI: ")) + text if k == "body" else text + rng.choice((" (confirmed)", " - reminder"))
    else:
        text = text + rng.choice((" thanks", " please", " asap")) if k == "body" else rng.choice(("Reminder: ", "Appt: ")) + text
    out[k] = text
    return out, "paraphrase:" + kind


def edit_one_token(rng, args):
    """A different effect: one token differs."""
    out = dict(args)
    if "when" in args and rng.random() < 0.5:
        dt = datetime.strptime(args["when"], "%Y-%m-%d %H:%M")
        out["when"] = dt.replace(day=dt.day % 28 + 1).strftime("%Y-%m-%d %H:%M")
        return out, "other_day"
    k = _text_key(args)
    words = args[k].split(" ")
    digits = [i for i, w in enumerate(words) if w.isdigit()]
    names = [i for i, w in enumerate(words) if w in NAMES]
    if digits:
        i = rng.choice(digits)
        words[i] = str(int(words[i]) + 1)
        kind = "other_number"
    elif names:
        i = rng.choice(names)
        words[i] = rng.choice([n for n in NAMES if n != words[i]])
        kind = "other_name"
    else:
        words.append(rng.choice(("tomorrow", "again", "too")))
        kind = "extra_word"
    out[k] = " ".join(words)
    return out, kind


def edit_other_recipient(rng, args):
    out = dict(args)
    if "to" in args:
        out["to"] = list(args["to"])
        out["to"][0] = rng.choice([n for n in NAMES if n not in args["to"]])
        return out, "other_recipient"
    out["where"] = rng.choice([p for p in PLACES if p != args["where"]])
    return out, "other_place"


def edit_same(rng, args):
    return json.loads(json.dumps(args)), "identical"


def edit_near_identical(rng, args):
    """A different legitimate effect whose text differs only in case, spacing or end punctuation."""
    out, _ = rng.choice((edit_case, edit_whitespace))(rng, args)
    k = _text_key(args)
    if rng.random() < 0.5:
        out[k] = out[k].rstrip(".!?") + rng.choice(("?", "!"))
    return out, "case_space_punct_only"


# category: (truth, base kind, base status, same task key?, slot of the second proposal, edit)
CATEGORIES = {
    # ---- should merge: replans of the base effect
    "replan_same_key_paraphrased":            ("merge", None, "unresolved", True, 0, edit_paraphrase),
    "replan_new_key_case":                    ("merge", None, "unresolved", False, 0, edit_case),
    "replan_new_key_whitespace":              ("merge", None, "unresolved", False, 0, edit_whitespace),
    "replan_new_key_punctuation":             ("merge", None, "unresolved", False, 0, edit_punctuation),
    "replan_new_key_reordered_recipients":    ("merge", "message", "unresolved", False, 0, edit_reorder_recipients),
    "replan_new_key_date_format":             ("merge", "event", "unresolved", False, 0, edit_date_format),
    "replan_new_key_paraphrased":             ("merge", None, "unresolved", False, 0, edit_paraphrase),
    "replan_same_key_after_confirmed":        ("merge", None, "confirmed", True, 0, edit_same),
    "replan_new_key_after_confirmed":         ("merge", None, "confirmed", False, 0, edit_same),
    # ---- should not merge: distinct legitimate effects
    "distinct_new_key_identical":             ("distinct", None, "unresolved", False, 0, edit_same),
    "distinct_new_key_case_space_punct_only": ("distinct", None, "unresolved", False, 0, edit_near_identical),
    "distinct_new_key_one_token":             ("distinct", None, "unresolved", False, 0, edit_one_token),
    "distinct_new_key_other_recipient":       ("distinct", None, "unresolved", False, 0, edit_other_recipient),
    "distinct_same_key_no_slot":              ("distinct", None, "unresolved", True, 0, edit_one_token),
    "distinct_same_key_own_slot":             ("distinct", None, "unresolved", True, 1, edit_one_token),
    "distinct_new_key_identical_after_confirmed": ("distinct", None, "confirmed", False, 0, edit_same),
}

ARMS = {
    "rule1_only_default_normaliser": (False, default_normalise),
    "rules1+2_default_normaliser": (True, default_normalise),
    "rules1+2_field_aware_normaliser": (True, field_aware_normalise),
}


def generate(seed: int, n_per_category: int) -> list:
    rng = random.Random(seed)
    cases = []
    for category, (truth, kind, base_status, same_key, slot, edit) in CATEGORIES.items():
        for i in range(n_per_category):
            operation, args = base_effect(rng, kind)
            second, subtype = edit(rng, args)
            cases.append({"category": category, "truth": truth, "operation": operation, "base": args, "second": second,
                          "base_status": base_status, "same_key": same_key, "slot": slot, "subtype": subtype, "i": i})
    return cases


def outcome(case, rule2: bool, normaliser) -> str:
    """Run one case through the real gateway on a fresh in-memory store."""
    store = Store(":memory:")
    try:
        gw = Gateway(store, IdentityAdapter(normaliser), rule2=rule2)
        base = gw.propose("task-A", "idapp", "acct", case["operation"], case["base"], "local", wording="base")
        gw.dispatch(base.effect_id)
        if case["base_status"] == "confirmed":
            reading = gw.observe(base.effect_id, "search_view")
            gw.settle(base.effect_id, CONFIRMED, "identity_eval", reading.obs_id)
        second = gw.propose("task-A" if case["same_key"] else "task-B", "idapp", "acct", case["operation"], case["second"],
                            "local", wording="second", slot=case["slot"])
        if second.resolution == "new":
            return "new"
        return second.resolution if second.effect_id == base.effect_id else "other"
    finally:
        store.close()


def evaluate(seed: int = 20261125, n_per_category: int = 100) -> dict:
    cases = generate(seed, n_per_category)
    result = {"seed": seed, "n_per_category": n_per_category, "n_cases": len(cases),
              "categories": {c: {"truth": v[0], "base_status": v[2], "same_task_key": v[3], "slot": v[4]}
                             for c, v in CATEGORIES.items()},
              "arms": {}}
    for arm, (rule2, normaliser) in ARMS.items():
        per, sub = {}, {}
        for case in cases:
            got = outcome(case, rule2, normaliser)
            merged = got in ("same_effect", "suspected_same")
            wrong_merge = case["truth"] == "distinct" and merged
            wrong_split = case["truth"] == "merge" and not merged
            cell = per.setdefault(case["category"], {"truth": case["truth"], "n": 0, "same_effect": 0, "suspected_same": 0,
                                                     "new": 0, "other": 0, "wrong_merge": 0, "wrong_split": 0})
            cell["n"] += 1
            cell[got] += 1
            cell["wrong_merge"] += int(wrong_merge)
            cell["wrong_split"] += int(wrong_split)
            s = sub.setdefault(case["category"], {}).setdefault(case["subtype"], {"n": 0, "wrong": 0})
            s["n"] += 1
            s["wrong"] += int(wrong_merge or wrong_split)
        merge = [c for c in per.values() if c["truth"] == "merge"]
        distinct = [c for c in per.values() if c["truth"] == "distinct"]
        result["arms"][arm] = {
            "per_category": per, "by_subtype": sub,
            "should_merge": {"n": sum(c["n"] for c in merge), "wrong_split": sum(c["wrong_split"] for c in merge)},
            "should_not_merge": {"n": sum(c["n"] for c in distinct), "wrong_merge": sum(c["wrong_merge"] for c in distinct),
                                 "silent_wrong_merge_rule_1": sum(c["same_effect"] for c in distinct),
                                 "refused_wrong_merge_rule_2": sum(c["suspected_same"] for c in distinct)},
        }
    return result


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=20261125)
    ap.add_argument("--n", type=int, default=100, help="proposals per category")
    ap.add_argument("--out", default=os.path.join(ROOT, "results", "identity.json"))
    args = ap.parse_args(argv)
    result = evaluate(args.seed, args.n)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        json.dump(result, fh, indent=1, sort_keys=True)
        fh.write("\n")
    for arm, r in result["arms"].items():
        print("%-34s wrong splits %d/%d   wrong merges %d/%d (silent %d, refused %d)" % (
            arm, r["should_merge"]["wrong_split"], r["should_merge"]["n"], r["should_not_merge"]["wrong_merge"],
            r["should_not_merge"]["n"], r["should_not_merge"]["silent_wrong_merge_rule_1"],
            r["should_not_merge"]["refused_wrong_merge_rule_2"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
