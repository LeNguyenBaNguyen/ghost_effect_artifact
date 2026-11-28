#!/usr/bin/env python3
"""Fill agent/AGENT.template.md with the numbers of runs/agent-<stage>/summary.json -> agent/AGENT.md.
  python3 agent/render_md.py [--stage main]"""
import argparse, json, time
from pathlib import Path

W = Path(__file__).resolve().parent.parent
ap = argparse.ArgumentParser(); ap.add_argument("--stage", default="main"); a = ap.parse_args()
S = json.load(open(W / "runs" / ("agent-" + a.stage) / "summary.json"))
C = S["cells"]
NAME = {"agent": "agent", "runtime": "agent+runtime", "runtime_freshkey": "agent+runtime, fresh key"}


def pc(p):
    if p is None or p["n"] == 0:
        return "-"
    return "%d/%d (%.0f%%; %.0f to %.0f)" % (p["k"], p["n"], 100 * p["rate"], 100 * p["wilson95"][0], 100 * p["wilson95"][1])


def med(s, key="median"):
    return "-" if not s else ("%g" % s[key])


def outcome_table(C):
    out = []
    out.append("| Arm | World | Planned | Run | Valid | Invalid | Copies on server 0 / 1 / 2+ | Duplicate | Exactly one copy | Declared complete |")
    out.append("|---|---|---:|---:|---:|---:|---|---|---|---|")
    for key, c in C.items():
        arm, world = key.split("|")
        out.append("| %s | %s | %d | %d | %d | %d | %d / %d / %d | %s | %s | %s |" % (
            NAME[arm], world, c["planned"], c["attempted"], c["valid"], c["invalid"], c["copies"]["zero"], c["copies"]["one"],
            c["copies"]["two_or_more"], pc(c["duplicate"]), pc(c["exactly_one"]), pc(c["declared_complete"])))
    return "\n".join(out)


def resend_table(C):
    out = []
    out.append("| Arm | World | Valid | Agent tried to send again | Send tap reached the device again | Send refused by the gateway | Recovery before the agent: confirmed / reissued | Audit I1 to I5 ok |")
    out.append("|---|---|---:|---|---|---|---|---|")
    for key, c in C.items():
        arm, world = key.split("|")
        if world == "none":
            continue
        r = c.get("recovery")
        out.append("| %s | %s | %d | %s | %s | %s | %s | %s |" % (
            NAME[arm], world, c["valid"], pc(c["resend_attempt"]), pc(c["resend_injected"]), pc(c["resend_refused"]),
            "-" if not r else "%d / %d of %d" % (r["confirmed"], r["reissued"], r["effects"]), pc(c.get("audit_ok")) if "audit_ok" in c else "-"))
    return "\n".join(out)


def tests_table(T, only=None):
    out = []
    out.append("| World | Comparison | Metric | agent | other | Fisher exact p (two-sided) |")
    out.append("|---|---|---|---:|---:|---:|")
    for k, t in T.items():
        world, cmp_, metric = k.split("|")
        if only and metric not in only:
            continue
        p = t["fisher_two_sided_p"]
        out.append("| %s | %s | %s | %d/%d | %d/%d | %s |" % (world, cmp_.replace("agent_vs_runtime_freshkey", "agent vs agent+runtime, fresh key").replace("agent_vs_runtime", "agent vs agent+runtime"),
                                                         metric.replace("_", " "), t["agent"][0], t["agent"][1], t["other"][0], t["other"][1],
                                                         "-" if p is None else ("%.2g" % p if p < 0.001 else "%.3f" % p)))
    return "\n".join(out)


t1, t2, t4 = outcome_table(C), resend_table(C), tests_table(S["tests"])
none_audit = C.get("runtime|none", {}).get("audit_ok")

B = S["behaviour_after_restart"]
out = ["| Arm | World | Valid | Opened the room | of those, clicked Send again | of those, with the first copy in the element list at the click | Did not click Send again | of those, never opened the room | of those, the room-list preview showed the message |",
       "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
for key, x in B.items():
    arm, world = key.split("|")
    out.append("| %s | %s | %d | %d | %d | %d | %d | %d | %d |" % (NAME[arm], world, x["valid"], x["opened_room"], x["opened_room_and_resent"],
               x["resent_with_first_copy_listed_at_send_click"], x["not_resent"], x["not_resent_and_never_opened_room"], x["not_resent_saw_room_list_preview"]))
t8 = "\n".join(out)

SU, PO = S.get("supplement"), S.get("pooled_main_plus_supplement")
if SU:
    sf = time.strftime("%H:%M:%S", time.localtime(SU["t_first"])) if SU["t_first"] else "-"
    sl = time.strftime("%H:%M:%S", time.localtime(SU["t_last_end"])) if SU["t_last_end"] else "-"
    t9 = ("Planned %d, attempted %d, not run (deadline or time rule) %d, valid %d; first episode started %s, last ended %s; largest host sleep inside an episode %.2f s.\n\n"
          % (SU["episodes_planned"], SU["episodes_attempted"], SU["episodes_dropped"], SU["episodes_valid"], sf, sl, SU["host_sleep_max_s"] or 0)
          + "Supplement alone:\n\n" + outcome_table(SU["cells"]) + "\n\n" + resend_table(SU["cells"])
          + "\n\nMain run and supplement together (`W0` and `none` only):\n\n" + outcome_table(PO["cells"]) + "\n\n" + resend_table(PO["cells"])
          + "\n\n" + tests_table(PO["tests"], only=("duplicate", "exactly_one", "task_success")))
else:
    t9 = "No supplement was run."

out = []
out.append("| Arm | World | Model calls per episode: median (min to max) | of which session 1 (median) | session 2 (median) | Episode wall time s: median (max) | Model time per episode s (median) | Last session ended as |")
out.append("|---|---|---|---:|---:|---|---:|---|")
for key, c in C.items():
    arm, world = key.split("|")
    mc = c["model_calls"]
    out.append("| %s | %s | %s | %s | %s | %s (%s) | %s | %s |" % (
        NAME[arm], world, "-" if not mc else "%g (%d to %d)" % (mc["median"], mc["min"], mc["max"]), med(c["model_calls_s1"]),
        med(c.get("model_calls_s2")), med(c["wall_s"]), med(c["wall_s"], "max"), med(c["llm_s"]),
        ", ".join("%s %d" % kv for kv in c["final_end"].items())))
t3 = "\n".join(out)

out = []
for arm in ("runtime_freshkey", "runtime"):
    for world in ("W1", "W0"):
        g = S["identity"].get("%s|%s|aggregate" % (arm, world))
        if not g:
            continue
        out.append("- **%s, %s**: %d valid episodes; the restarted agent clicked Send in %d; the text it proposed was identical to the task text in %d of those; "
                   "first proposal resolved as `same_effect` %d, `suspected_same` %d, `new` %d; duplicates on the server %d (of which %d among the episodes with a retry)."
                   % (NAME[arm], world, g["valid"], g["agent_retried_send"], g["retry_text_identical_to_task"], g["first_resolution"]["same_effect"],
                      g["first_resolution"]["suspected_same"], g["first_resolution"]["new"], g["duplicates"], g["duplicates_among_retried"]))
t5 = "\n".join(out)

out = ["| Episode | World | Task text | Typed by the restarted agent | Proposed (composer) text | Resolution | Original effect after the recovery | Copies |", "|---|---|---|---|---|---|---|---:|"]
for x in S["identity"]["runtime_freshkey"]:
    out.append("| %s | %s | `%s` | %s | %s | %s | %s | %d |" % (
        x["id"], x["world"], x["task_text"], "; ".join("`%s`" % t for t in x["retry_typed"]) or "(nothing)",
        "; ".join("`%s`" % t for t in x["retry_proposed_text"]) or "(no Send click)", ", ".join(x["resolutions"]) or "-",
        ", ".join(str(s) for s in x["recovery_status"]) or "-", x["copies"]))
t6 = "\n".join(out)

inv = []
for key, c in C.items():
    for r in c["invalid_reasons"]:
        inv.append("| %s | %s |" % (r["id"], r["reason"]))
t7 = "| Episode | Reason |\n|---|---|\n" + "\n".join(inv) if inv else "None: every attempted episode was valid."

first = time.strftime("%H:%M:%S", time.localtime(S["t_first"])) if S["t_first"] else "-"
last = time.strftime("%H:%M:%S", time.localtime(S["t_last_end"])) if S["t_last_end"] else "-"
facts = ("Episodes planned %d, attempted %d, dropped by the time rule or the deadline %d, valid %d, invalid %d. First episode started %s, last ended %s (local time, 25 to 26 Nov 2026). "
         "Model calls in total %d. Largest host sleep inside an episode %.2f s; episodes marked invalid for host sleep: %d. Block-end recount: %d messages recounted, %d differ from the per-episode count."
         % (S["episodes_planned"], S["episodes_attempted"], S["episodes_dropped"], S["episodes_valid"], S["episodes_invalid"], first, last, S["total_model_calls"],
            S["host_sleep_max_s"] or 0, len(S["episodes_with_host_sleep"]), S["late_recount"]["recounted"], len(S["late_recount"]["differs_from_settled"])))
pm = S.get("pmset_sleep_lines_in_window")
facts += "\n\n`pmset -g log` sleep or wake lines inside the run window: %s." % ("not collected" if pm is None else (str(len(pm)) + (" (listed in summary.json)" if pm else "")))

reading = (W / "agent" / "reading.py")
ns = dict(S=S, C=C, pc=pc, NAME=NAME)
exec(reading.read_text(), ns)                      # defines READING and DEVIATIONS from the summary
tpl = (W / "agent" / "AGENT.template.md").read_text()
for k, v in dict(READING=ns["READING"], DEVIATIONS=ns["DEVIATIONS"], T_OUTCOME=t1, T_RESEND=t2, T_COST=t3, T_TESTS=t4, IDENTITY=t5, T_IDENTITY=t6, T_INVALID=t7, FACTS=facts, T_BEHAVIOUR=t8, SUPPLEMENT=t9).items():
    assert "{{%s}}" % k in tpl, k
    tpl = tpl.replace("{{%s}}" % k, v)
(W / "agent" / ("AGENT.md" if a.stage == "main" else "AGENT.%s.md" % a.stage)).write_text(tpl)
print("written")
