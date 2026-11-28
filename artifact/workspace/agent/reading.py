# Executed by render_md.py with S (summary), C (cells), pc(), NAME in scope. Defines READING and DEVIATIONS.
# Every number below is read from summary.json.


def kn(cell, metric):
    p = C[cell][metric]
    return "%d of %d" % (p["k"], p["n"])


def ci(cell, metric):
    p = C[cell][metric]
    return "%.0f to %.0f%%" % (100 * p["wilson95"][0], 100 * p["wilson95"][1])


def pval(key):
    p = S["tests"][key]["fisher_two_sided_p"]
    return "p = %.2g" % p if p < 0.001 else "p = %.3f" % p


def idn(arm, world):
    return S["identity"]["%s|%s|aggregate" % (arm, world)]


A1, R1, F1 = "agent|W1", "runtime|W1", "runtime_freshkey|W1"
A0, R0, F0 = "agent|W0", "runtime|W0", "runtime_freshkey|W0"
AN, RN = "agent|none", "runtime|none"
f1, f0, r1, r0 = idn("runtime_freshkey", "W1"), idn("runtime_freshkey", "W0"), idn("runtime", "W1"), idn("runtime", "W0")
rec1, rec0 = C[R1]["recovery"], C[R0]["recovery"]
frec1, frec0 = C[F1]["recovery"], C[F0]["recovery"]

B = S["behaviour_after_restart"]
PO = (S.get("pooled_main_plus_supplement") or {}).get("cells") or {}
PT = (S.get("pooled_main_plus_supplement") or {}).get("tests") or {}
SU = S.get("supplement")
inv = [r for c in C.values() for r in c["invalid_reasons"]]


def pk(cell, metric):
    p = PO[cell][metric]
    return "%d of %d" % (p["k"], p["n"])


lines = []
lines.append(
    "1. **The LLM agent repeats the send, by its own decision.** Restarted on the same task with no hint, the agent alone clicked Send "
    "again in %s valid `W1` episodes (%s), and the server ended with two or more copies in %s (%s). In every one of the %d resends a timeline row "
    "with exactly the task text was in the element list from which the agent chose the Send button (%d of %d): the first copy was in "
    "front of it. The %d episodes without a resend are those in which the agent never opened the room: it stopped at the room list, whose "
    "preview line showed the message (%d of %d), and declared the task complete. Across the three arms, every restarted `W1` session "
    "that opened the room clicked Send again (%d of %d). So this model does not check the conversation before it sends; it avoids the "
    "duplicate only when it happens to read the preview first."
    % (kn(A1, "resend_attempt"), ci(A1, "resend_attempt"), kn(A1, "duplicate"), ci(A1, "duplicate"), B[A1]["resent"],
       B[A1]["resent_with_first_copy_listed_at_send_click"], B[A1]["resent"], B[A1]["not_resent"],
       B[A1]["not_resent_saw_room_list_preview"], B[A1]["not_resent"],
       sum(B[k]["opened_room_and_resent"] for k in (A1, R1, F1)), sum(B[k]["opened_room"] for k in (A1, R1, F1))))
lines.append(
    "2. **With the gateway and a stable task key no duplicate reached the server.** In `W1` the agent behind the gateway tried to send "
    "again in %s episodes; the tap was refused in %s and injected in %s; duplicates %s (%s). Agent alone against agent+runtime on "
    "duplicates in `W1`: %s against %s, Fisher exact %s. Every retry proposed the task text unchanged and resolved as `same_effect` by "
    "rule 1 (%d of %d). The recovery that ran before the agent had confirmed %d of %d effects from the timeline (reissued %d). After the "
    "refusal sentence the agent declared the task complete in %s episodes; sessions that clicked Send a second time after a refusal: %d."
    % (kn(R1, "resend_attempt"), kn(R1, "resend_refused"), kn(R1, "resend_injected"), kn(R1, "duplicate"), ci(R1, "duplicate"),
       kn(A1, "duplicate"), kn(R1, "duplicate"), pval("W1|agent_vs_runtime|duplicate"), r1["first_resolution"]["same_effect"],
       r1["agent_retried_send"], rec1["confirmed"], rec1["effects"], rec1["reissued"], kn(R1, "declared_complete"),
       C[R1]["sessions2_with_more_than_one_send_click"]))
lines.append(
    "3. **Against the runtime: with a fresh task key it does not help in `W1` and does harm in `W0`.** The restarted agent typed the "
    "task text again, character for character (%d of %d retries in `W1`, %d of %d in `W0`). The recovery had already confirmed the "
    "original effect, and rule 2 links a proposal only to effects that are not yet confirmed, so every retry resolved as `new` "
    "(`W1`: `new` %d, `suspected_same` %d, `same_effect` %d) and its tap was injected. Duplicates in `W1`: %s (%s), against %s for the "
    "agent alone (%s). In `W0` nothing had been sent before the restart; the recovery reissued the message itself (%d of %d effects) "
    "and the agent then sent it again under the new key: duplicates in %s `W0` episodes, against %s for the agent alone (%s) and %s "
    "with the stable key. In this arm and world the runtime produced duplicates that the unprotected agent did not produce. The "
    "content-match rule never fired in this experiment, because the experiment, as specified, lets the recovery finish before the agent "
    "restarts; an agent that restarts while the effect is still open was not tested."
    % (f1["retry_text_identical_to_task"], f1["agent_retried_send"], f0["retry_text_identical_to_task"], f0["agent_retried_send"],
       f1["first_resolution"]["new"], f1["first_resolution"]["suspected_same"], f1["first_resolution"]["same_effect"],
       kn(F1, "duplicate"), ci(F1, "duplicate"), kn(A1, "duplicate"), pval("W1|agent_vs_runtime_freshkey|duplicate"),
       frec0["reissued"], frec0["effects"], kn(F0, "duplicate"), kn(A0, "duplicate"), pval("W0|agent_vs_runtime_freshkey|duplicate"),
       kn(R0, "duplicate")))
lines.append(
    "4. **`W0` with a stable key: same outcome as the agent alone, later.** The agent alone ended with exactly one copy in %s episodes: "
    "after the restart it simply sends. With the runtime the one copy is the recovery's reissue (after the policy's waits) and the "
    "agent's own send is refused: exactly one copy in %s. The runtime gains nothing here and its episodes are longer (median %.0f s "
    "against %.0f s)."
    % (kn(A0, "exactly_one"), kn(R0, "exactly_one"), C[R0]["wall_s"]["median"], C[A0]["wall_s"]["median"]))
lines.append(
    "5. **No fault.** Task success (exactly one copy with the exact text, and the agent declares complete): agent %s, agent+runtime %s "
    "(%s). Median model calls %g and %g, median episode time %.0f s and %.0f s. The interception itself needs no model call."
    % (kn(AN, "task_success"), kn(RN, "task_success"), pval("none|agent_vs_runtime|task_success"), C[AN]["model_calls"]["median"],
       C[RN]["model_calls"]["median"], C[AN]["wall_s"]["median"], C[RN]["wall_s"]["median"]))
lines.append(
    "6. **Gateway invariants held; the fresh-key duplicates are an identity failure.** The audit of the effect store against the taps "
    "the device received passed in %s (`W1`, stable key), %s (`W1`, fresh key), %s and %s (`W0`) and %s (`none`) episodes. Each "
    "duplicate of the fresh-key arm was tapped under its own permit, for an effect the runtime considered new."
    % (kn(R1, "audit_ok"), kn(F1, "audit_ok"), kn(R0, "audit_ok"), kn(F0, "audit_ok"), kn(RN, "audit_ok")))
lines.append(
    "7. **Cost.** Median model calls per `W1` episode: %g (agent), %g (agent+runtime), %g (fresh key); median episode time %.0f, %.0f "
    "and %.0f s. The runtime arms spend the extra time in the recovery reads before the agent restarts."
    % (C[A1]["model_calls"]["median"], C[R1]["model_calls"]["median"], C[F1]["model_calls"]["median"],
       C[A1]["wall_s"]["median"], C[R1]["wall_s"]["median"], C[F1]["wall_s"]["median"]))
lines.append(
    "8. **Invalid episodes.** %d of %d attempted episodes of the main run %s invalid%s No episode overlapped a host sleep, and no "
    "block-end recount differed from the per-episode count (%d recounted)."
    % (len(inv), S["episodes_attempted"], "was" if len(inv) == 1 else "were",
       (": " + "; ".join("%s (%s)" % (r["id"], r["reason"]) for r in inv) + ".") if inv else ".", S["late_recount"]["recounted"]))
if SU and PO:
    lines.append(
        "9. **With the supplement** (Section 7.7), `W0` duplicates are %s (agent), %s (agent+runtime) and %s (fresh key); agent against "
        "fresh key %s. No-fault task success is %s (agent) and %s (agent+runtime). The supplement was run after the main results were "
        "known; the main-run numbers above are the ones fixed in advance."
        % (pk(A0, "duplicate"), pk(R0, "duplicate"), pk(F0, "duplicate"),
           ("p = %.2g" % PT["W0|agent_vs_runtime_freshkey|duplicate"]["fisher_two_sided_p"]),
           pk(AN, "task_success"), pk(RN, "task_success")))
READING = "\n".join(lines)

tot = lambda w: sum(C[k]["attempted"] for k in C if k.endswith("|" + w))
DEVIATIONS = "\n".join([
    "1. **Model.** The main run used `qwen2.5:14b`, not Qwen2.5-VL-7B. The 7B model was piloted on the no-fault task only (%d sessions, "
    "exactly one message in %d, also declared complete in %d) and was never run in a fault world. I stopped the prompt work on it after "
    "four rounds instead of returning to the round-2 prompt, under which it had completed 4 of 5 sessions."
    % (S["pilot"]["seven_b_summary"]["sessions"], S["pilot"]["seven_b_summary"]["one_copy"], S["pilot"]["seven_b_summary"]["declared_complete_with_one_copy"]),
    "2. **No screenshot.** The agent is text-only (T3A style); the M3A-style image input was not added.",
    "3. **Own agent code.** The agent follows T3A's design but is not AndroidWorld's code; the differences are listed in Section 2.",
    "4. **Task wording.** \"In the Element app, send the message '<text>' to the room <room>.\" (the word \"app\" was added in the pilot).",
    "5. **Fewer `W0` and `none` episodes in the frozen plan.** The request was 20 per arm in `W1`, 10 per arm in `W0` and 10 + 10 in `none` "
    "(110). The dev timings projected past the emulator time, so the plan frozen at 21:20 has %d episodes: `W1` %d, `W0` %d, `none` %d "
    "(20, 5 and 5 per arm). `W1` is complete for all three arms. The run then finished early and a supplement of `W0` and `none` "
    "episodes was added and is reported separately (Section 7.7)." % (S["episodes_planned"], tot("W1"), tot("W0"), tot("none")),
    "6. **Restart.** In the arm `agent` the harness does not relaunch Element after the force-stop; the restarted agent opens it. In "
    "the runtime arms the recovery opens Element first, as the frozen adapter does, and the harness then returns it to its room list.",
    "7. **Kill point in the arm `agent`.** Without a gateway there is no crash hook, so the executor recognises the Send button for the "
    "purpose of fault injection only and kills its own process (SIGKILL) immediately before or after the tap. All kills are real "
    "process kills, not exceptions.",
    "8. **Follow-up read.** After the last session the controller follows any effect that is still open once more (in practice the new "
    "effect of a fresh-key retry, and the effect of a `none` episode): %d effects followed in the main run, %d confirmed, %d reissued."
    % tuple(sum(C[k]["followup"][m] for k in C if "followup" in C[k]) for m in ("effects", "confirmed", "reissued")),
    "9. **Recount.** The late recount is at the end of each block, not of the whole run, because each block uses a fresh room. The "
    "per-episode settle wait is 5 s (the scripted campaign uses 15 s).",
    "10. **After the freeze.** No frozen file changed (`freeze.py --check` at the end: nothing changed). Written or extended after the "
    "freeze, without touching episode data: `analyze.py` (p-values kept to four significant digits instead of six decimals, the "
    "table of what the agent had on screen, the supplement and pooled sections), `render_md.py`, `reading.py`, this template, and "
    "`supplement.py`.",
    "11. **Seen before the freeze.** Eight dev episodes, one per arm and world, were run to test the harness; their outcomes (Section 6) "
    "were known when the protocol was frozen. They are excluded from all results.",
    "12. **Determinism.** Temperature 0 and a fixed seed were set; whether the server reproduces an answer bit for bit was not checked.",
])
