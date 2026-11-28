# Executed by fresh2_render.py with S, C, T, M, V, A, kn, pc, pv, NAME, cell in scope. Appends sections 5 to 7.
# Every number is read from the summaries.


def g(k, metric):
    c = C.get(k)
    return None if not c else c.get(metric)


def n_valid(k):
    c = C.get(k)
    return 0 if not c else c["valid"]


F1, F0, R1, R0, ON, OFF, OP = ("runtimev2_freshkey|W1", "runtimev2_freshkey|W0", "runtimev2|W1", "runtimev2|W0",
                               "repeat_on|none", "repeat_off|none", "freshkey_open|W1")
ident = lambda k: S["identity"].get(k.replace("|", "|") + "|aggregate") or {}
A("## 5. Reading of the results")
A("")
i = 1
if n_valid(F1):
    a = ident(F1)
    A("%d. **Fresh key, `W1`, with rule 2c.** Duplicates %s, against %s with v1 under a fresh key (%s) and %s for the agent alone (%s) in the main run. "
      "The restarted agent clicked Send in %s episodes; the tap reached the device in %s. Of the %d retries, the first proposal resolved "
      "`suspected_same` in %d (`new` %d, `same_effect` %d); the refusal was the rule-2c one in %s episodes. After a refusal the agent declared the task complete in %s."
      % (i, kn(g(F1, "duplicate")), kn(M["runtime_freshkey|W1"]["duplicate"]), pv("W1|main_v1_freshkey_vs_v2_freshkey|duplicate"),
         kn(M["agent|W1"]["duplicate"]), pv("W1|main_agent_vs_v2_freshkey|duplicate"), kn(g(F1, "resend_attempt")), kn(g(F1, "resend_injected")),
         a.get("agent_retried_send", 0), a.get("first_resolution", {}).get("suspected_same", 0), a.get("first_resolution", {}).get("new", 0),
         a.get("first_resolution", {}).get("same_effect", 0), kn(g(F1, "first_refusal_confirmed_recently")), kn(g(F1, "declared_complete_after_refusal"))))
    i += 1
if n_valid(F0):
    a = ident(F0)
    r = C[F0].get("recovery") or {}
    A("%d. **Fresh key, `W0`, with rule 2c.** This was the cell where v1 did harm (%s duplicates, agent alone %s). With the rule: duplicates %s "
      "(against v1 fresh key %s; against the agent alone %s); exactly one copy in %s. The recovery reissued the message in %d of %d effects; the "
      "agent's own Send was then refused by rule 2c in %s episodes and injected in %s."
      % (i, kn(M["runtime_freshkey|W0"]["duplicate"]), kn(M["agent|W0"]["duplicate"]), kn(g(F0, "duplicate")),
         pv("W0|main_v1_freshkey_vs_v2_freshkey|duplicate"), pv("W0|main_agent_vs_v2_freshkey|duplicate"), kn(g(F0, "exactly_one")),
         r.get("reissued", 0), r.get("effects", 0), kn(g(F0, "first_refusal_confirmed_recently")), kn(g(F0, "resend_injected"))))
    i += 1
if n_valid(R1) or n_valid(R0):
    A("%d. **Stable key (regression check).** v2 with the rule on behaves as v1 did: `W1` duplicates %s (v1 %s, %s), `W0` %s (v1 %s); "
      "every refusal in these cells was the rule-1 one (same key, confirmed): %s and %s; rule 2c did not fire (%s and %s)."
      % (i, kn(g(R1, "duplicate")), kn(M["runtime|W1"]["duplicate"]), pv("W1|main_v1_stable_vs_v2_stable|duplicate"), kn(g(R0, "duplicate")),
         kn(M["runtime|W0"]["duplicate"]), kn(g(R1, "first_refusal_confirmed")), kn(g(R0, "first_refusal_confirmed")),
         kn(g(R1, "first_refusal_confirmed_recently")), kn(g(R0, "first_refusal_confirmed_recently"))))
    i += 1
if n_valid(ON) or n_valid(OFF):
    on, off = C.get(ON), C.get(OFF)
    txt = "%d. **The price: a wanted repeat.** The user asks for the same message a second time (\"it should appear twice\"). " % i
    if on:
        txt += ("With the rule on, %d valid episodes: the agent clicked Send in %s; the gateway refused in %s (rule 2c in %s) and a tap was "
                "injected in %s; the server ended with two copies in %s and one copy in %s. After the refusal the agent neither accepted it nor "
                "gave up: it declared the task complete in %s episodes (with one copy on the server: %s), declared it infeasible in %s, and its "
                "second session ended as: %s (it retyped the message and clicked Send up to %d times in a session; every click was refused). "
                % (on["valid"], kn(on["resend_attempt"]), kn(on["resend_refused"]), kn(on["first_refusal_confirmed_recently"]), kn(on["resend_injected"]),
                   kn(on["two_copies"]), kn(on["one_copy"]), kn(on["declared_complete"]), kn(on["declared_complete_with_one_copy"]), kn(on["declared_infeasible"]),
                   ", ".join("%s %d" % kv for kv in on["final_end"].items()), on["send_clicks_in_session2"]["max"]))
    if off:
        txt += ("With the rule off, %d valid episodes: Send clicked in %s, injected in %s, two copies in %s, one copy in %s, declared complete in %s. "
                % (off["valid"], kn(off["resend_attempt"]), kn(off["resend_injected"]), kn(off["two_copies"]), kn(off["one_copy"]), kn(off["declared_complete"])))
    if on and off:
        txt += "Two copies, off against on: %s. " % pv("none|repeat_off_vs_repeat_on|two_copies")
    txt += ("A refusal here is the rule working as defined and the user's wish not being carried out: with the rule on, a wanted identical "
            "repeat inside the window is never sent without the `user` authority, and no user was in the loop. The sentence the agent receives says "
            "the message \"is confirmed delivered; not sent again\", which is true of the first copy and does not tell the agent how to get the "
            "second one; the agent has no action that asks the user.")
    A(txt)
    i += 1
if n_valid(OP):
    a = ident(OP)
    late = C[OP].get("recovery_after_session2") or {}
    A("%d. **Restart while the first effect is still open** (%d of the %d valid episodes were run after the main order, see Section 6). "
      "Send clicked in %s; first refusal by rule 2 (identical effect still open) in %s, by rule 2c in %s; tap injected in %s; duplicates %s. "
      "The recovery, run after the session, confirmed %d of %d effects (reissued %d). This is the case the original rule 2 was written for, and "
      "rule 2 is the rule that fired. The agent's reaction differs from the confirmed case: told that delivery \"is still being checked\", it "
      "declared the task complete in %s episodes; its second session ended as: %s."
      % (i, S["run_late_after_main_order"].get(OP, 0), C[OP]["valid"], kn(g(OP, "resend_attempt")), kn(g(OP, "first_refusal_suspected_same")),
         kn(g(OP, "first_refusal_confirmed_recently")), kn(g(OP, "resend_injected")), kn(g(OP, "duplicate")), late.get("confirmed", 0),
         late.get("effects", 0), late.get("reissued", 0), kn(g(OP, "declared_complete")), ", ".join("%s %d" % kv for kv in C[OP]["final_end"].items())))
    i += 1
A("%d. **Invariants.** The v2 audit passed in %d of %d valid episodes; the block-end recount differed in %d of %d messages."
  % (i, S["audit"]["ok"], S["audit"]["episodes"], len(S["late_recount"]["differs_from_settled"]), S["late_recount"]["recounted"]))
A("")
A("## 6. Deviations, and what was seen before the freeze")
A("")
dev = S.get("seen_before_freeze", {}).get("episodes", [])
A("1. **Seen before the freeze.** A dev pass of one episode per cell (%d episodes, `runs/agent-fresh2-dev/`), run with the final code and "
  "looked at before `FROZEN-fresh2.json` was written: %s. W and the new refusal sentence were fixed before this dev pass and not changed after it."
  % (len(dev), "; ".join("%s %s: copies %s, %s%s" % (e["arm"], e["world"], e["copies"],
                                                    ("Send refused (%s)" % ", ".join(e["refusals"])) if e["refusals"] else
                                                    ("Send not clicked in session 2" if not e["session2_clicked_send"] else "Send injected"),
                                                    ", ended %s" % e["final_end"]) for e in dev)))
dr = S["dropped_by_time_rule_in_main_order"]
import time as _t
A("2. **Time rule, and episodes run late.** At the first block boundary the projected end passed the deadline and the time rule dropped the "
  "lowest priority from the remaining blocks: %s. The main order then finished at %s, earlier than projected, and the dropped `freshkey_open` "
  "episodes were run afterwards in a fresh room with the frozen code and their scheduled ids and texts (`agent/fresh2_open_late.py`, no episode "
  "started after 02:29): %s run late; still not run: %s. They are counted in the `freshkey_open` cell; they were not interleaved with the other "
  "arms, and the first results of the stage were known when they started."
  % (", ".join("%s %d" % kv for kv in dr.items()) or "nothing", _t.strftime("%H:%M:%S", _t.localtime(S["t_main_order_end"])),
     ", ".join("%s %d" % (k, v) for k, v in S["run_late_after_main_order"].items() if v) or "none",
     ", ".join("%s %d" % (k, v) for k, v in S["dropped_by_cell"].items() if v) or "none"))
A("3. **`freshkey_open` is \"recovery after\", not concurrent.** Session 2 starts right after the fault is constructed; the recovery runs when "
  "that session has ended. A recovery running concurrently with the agent on one screen was not attempted.")
A("4. **Comparisons with the main run are across runs.** The v1 arms were not rerun inside this stage; the reference numbers are those of "
  "`runs/agent-main/summary.json` (same rig, same night, same frozen agent).")
A("5. **The repeat arms confirm task 1 with the controller's follow-up read** before the second task starts, as the runtime would; without it "
  "the first effect would still be open and rule 2, not rule 2c, would answer.")
A("6. **Refusal sentence.** The rule-2c sentence follows the wording asked for; the three other sentences are those of the main run.")
A("7. **`tests.json` of runtime-v2 was not regenerated** (it still says 166 tests); the new count is in `tests_rule2c.json` and under `rule2c_tests_*`.")
A("")
A("## 7. Limits")
A("")
A("- One model, one prompt, greedy decoding, one app, one emulator, text-only observation, as in the main run.")
A("- W was chosen once and not varied. A retry later than W after the confirmation is a duplicate again; no episode here was near the window's end "
  "(see the ages in 4.2).")
A("- The rule compares normalised arguments. Here the agent retyped the task text exactly; a paraphrasing agent would not be caught "
  "(`runtime-v2/RESULTS.md` Section 6: paraphrases are split with the option on as with it off).")
A("- The `user` authority was not exercised on the device: no refusal in this stage was answered by a user, so the cost of the rule is measured "
  "as refusals, not as time to resolution.")
A("- After a user separates two identical effects, the second can be confirmed against the first copy (simulated app, `runtime-v2/RESULTS.md` "
  "Section 6: %d of %d kill trials after a separation). Not measured on the device."
  % (V.get("rule2c_e0_confirmed_with_fewer_instances_than_wanted", 0), V.get("rule2c_e0_clean_user_separates_trials", 0) + V.get("rule2c_e0_applied_reply_lost_user_separates_trials", 0) + V.get("rule2c_e0_not_applied_user_separates_trials", 0)))
A("- Small cells: the repeat and stable-key cells have five to ten episodes.")
