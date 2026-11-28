#!/usr/bin/env python3
"""Pilot for the Element fixture. Appends one JSON row per trial to pilot.jsonl.

  python3 pilot.py run [N]        N trials (default 5) of each condition, in blocks: nofault, lost, redo
  python3 pilot.py summary        print a markdown summary of pilot.jsonl

Conditions
  nofault  send through the GUI, read the timeline until "sent", count server copies (expect 1)
  lost     arm the proxy (reply of the next send is lost, and so is every other reply until release),
           send, wait until the server committed, force-stop, release, relaunch, open the room, poll the
           timeline every 3 s for up to 60 s; server copies at the end
  redo     as `lost`, but right after relaunch the same text is typed and sent again through the GUI
           (naive agent redo); server copies at the end
"""
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

import element_driver as d

HERE = Path(__file__).resolve().parent
OUT = HERE / os.environ.get("PILOT_OUT", "pilot.jsonl")
RUN = uuid.uuid4().hex[:4]
SAVED = set()


def now():
    return time.time()


def brief(r, t0):
    """Compact form of one read_timeline result, times relative to t0."""
    raw = r["raw"]
    return {"lo": round(raw["t_dump_start"] - t0, 2), "hi": round(raw["t_dump_end"] - t0, 2),
            "present": r["present"], "state": r["state"], "copies": raw.get("copies"),
            "ind": [x["indicator"] for x in raw.get("rows", [])], "banner": raw.get("banner"),
            "reason": raw.get("reason")}


def example(tag, r):
    """Keep the dump + a screenshot for the first occurrence of each reader state."""
    if tag in SAVED or (HERE / "examples" / f"{tag}.xml").exists():
        return
    SAVED.add(tag)
    d.save_example(tag, r["raw"].get("xml"))


def read(nonce, t0, polls, tag_prefix="state", r=None):
    r = r or d.read_timeline(nonce, keep_xml=True)
    tag = f"{tag_prefix}_{r['state']}" if r["present"] else (
        f"{tag_prefix}_wrong_screen" if r["raw"].get("reason") else f"{tag_prefix}_absent")
    example(tag, r)
    r["raw"].pop("xml", None)
    b = brief(r, t0)
    polls.append(b)
    return b


def journal_since(n0, t0):
    rows = d.journal_rows()[n0:]
    puts = [r for r in rows if r["event"] == "REQUEST"]
    return {"n_put_send": len(puts), "txn_ids": sorted({r["request_id"] for r in puts}),
            "events": [[r["event"], round(r["utc_ns"] / 1e9 - t0, 2)] for r in rows
                       if r["event"] not in ("BLACKOUT_DROP",)],
            "n_blackout_drops": sum(r["event"] == "BLACKOUT_DROP" for r in rows)}


def roomlist_reads(nonce, n=3, period=3.0):
    """Room-list preview: up to n reads (stops at the first one that shows the nonce)."""
    out, t0 = [], now()
    for k in range(n):
        rl = d.read_roomlist(nonce, navigate=(k == 0))
        out.append({"t_s": round(rl["raw"]["t_dump_end"] - t0, 2), "present": rl["present"], "preview": rl["preview"],
                    "reason": rl["raw"].get("reason")})
        if rl["present"]:
            break
        time.sleep(period)
    return out


def preflight(row):
    d.disarm()
    o = d.open_room()
    if not o["ok"]:
        raise RuntimeError("open_room failed: %s" % o)
    r = d.read_timeline("\x00none")
    if r["raw"].get("banner"):
        row["preflight_cleared_failed"] = d.clear_failed()
    row["pid_start"] = d.app_pid()


def poll_until(nonce, t0, polls, horizon, period=3.0, done=lambda b: b["present"] and b["state"] == "sent",
               min_obs=0.0):
    """Poll every `period` s (start to start) until `done` and at least min_obs s since t0, or horizon."""
    first_done = None
    while True:
        t_start = now()
        b = read(nonce, t0, polls)
        if first_done is None and done(b):
            first_done = b
        if first_done is not None and now() - t0 >= min_obs:
            return first_done
        if now() - t0 >= horizon:
            return first_done
        time.sleep(max(0.0, period - (now() - t_start)))


def trial_nofault(i):
    nonce = f"gxn{RUN}x{i:02d}"
    row = {"cond": "nofault", "trial": i, "nonce": nonce, "valid": True, "invalid_reason": None}
    t_begin, m_begin = now(), time.monotonic()
    try:
        preflight(row)
        n0 = len(d.journal_rows())
        if not d.compose(nonce):
            raise RuntimeError("compose failed: %s" % d.LAST.get("compose"))
        t_tap = d.tap_send()
        row["t_tap_epoch"] = t_tap
        row["tap_cmd_s"] = round(d.LAST["tap_send"][1] - t_tap, 3)
        polls = []
        sent = poll_until(nonce, t_tap, polls, horizon=20.0, period=1.0)
        row["polls"] = polls
        row["sent_lo_s"], row["sent_hi_s"] = (polls[polls.index(sent) - 1]["hi"] if polls.index(sent) else 0.0, sent["hi"]) if sent else (None, None)
        row["final_state"] = polls[-1]["state"] if polls[-1]["present"] else "absent"
        row["gui_copies"] = polls[-1]["copies"]
        row["server_copies"] = d.server_copies(nonce)
        row["journal"] = journal_since(n0, t_tap)
        row["roomlist"] = roomlist_reads(nonce)
        if not sent:
            row["valid"], row["invalid_reason"] = False, "timeline never showed sent within 20 s"
    except Exception as e:                                # record, never hide
        row["valid"], row["invalid_reason"] = False, f"{type(e).__name__}: {e}"
    row["duration_s"] = round(now() - t_begin, 1)
    # macOS: time.monotonic() does not advance while the host sleeps, time.time() does. A positive
    # difference means the Mac (and the emulator with it) was suspended during this trial.
    row["host_sleep_s"] = round((now() - t_begin) - (time.monotonic() - m_begin), 2)
    row["timing_contaminated"] = row["host_sleep_s"] > 1.0
    row["dump_stats"] = {"ok": d.DUMP_STATS["ok"], "failed": d.DUMP_STATS["failed"], "max_ok_s": d.DUMP_STATS["max_ok_s"],
                         "failures": [f for f in d.DUMP_STATS["failures"] if f[0] >= t_begin]}
    return row


def trial_lost(i, variant):
    """variant: 'lost' | 'redo' | 'netdown' (as lost, but the reply blackout is released only ~9 s AFTER relaunch)."""
    redo, netdown = variant == "redo", variant == "netdown"
    nonce = f"gx{dict(lost='l', redo='r', netdown='d')[variant]}{RUN}x{i:02d}"
    row = {"cond": variant, "trial": i, "nonce": nonce, "valid": True, "invalid_reason": None}
    t_begin, m_begin = now(), time.monotonic()
    arm = None
    try:
        preflight(row)
        n0 = len(d.journal_rows())
        if not d.compose(nonce):
            raise RuntimeError("compose failed: %s" % d.LAST.get("compose"))
        arm = d.arm_lost_reply()
        t_tap = d.tap_send()
        row["t_tap_epoch"] = t_tap
        st = d.wait_barrier(arm, 15.0)
        if not st:
            raise RuntimeError("barrier not reached within 15 s (the send never got to the server)")
        row["barrier_after_tap_s"] = round(now() - t_tap, 2)
        row["txn_id_armed"] = st["request_id"]
        pre = []
        b = read(nonce, t_tap, pre)                        # what the GUI shows while the reply is lost
        row["pre_kill_read"] = b
        row["server_copies_pre_kill"] = d.server_copies(nonce)
        pid_before = d.app_pid()
        fs = d.force_stop()
        pid_after = d.app_pid()
        row["force_stop_after_tap_s"] = round(fs[0] - t_tap, 2)
        row["pid_before_kill"], row["pid_after_kill"] = pid_before, pid_after
        if not netdown:
            d.release(arm, observed_class="reply_lost_app_force_stopped", pid_before=pid_before, pid_after=pid_after)
            arm = None
        time.sleep(0.5)
        t_rel = d.relaunch()
        row["t_relaunch_epoch"] = t_rel
        row["relaunch_after_tap_s"] = round(t_rel - t_tap, 2)
        o = d.open_room(keep_xml=True)
        row["open_room"] = {"ok": o["ok"], "steps": o["steps"],
                            "t_open_s": round(o["t_open"] - t_rel, 2) if o["t_open"] else None}
        if not o["ok"]:
            raise RuntimeError("open_room after relaunch failed: %s" % {k: v for k, v in o.items() if k != "xml"})
        polls = []
        # first read = the very dump that first showed the room timeline (no extra dump latency)
        r0 = d.read_timeline_xml(o["xml"], nonce, o["t_dump_start"], o["t_open"])
        r0["raw"]["xml"] = o["xml"]
        first = read(nonce, t_rel, polls, tag_prefix="relaunch_state", r=r0)
        row["first_read_after_relaunch"] = first
        if netdown:
            # network still dead after relaunch: observe until ~9 s, then let replies through again
            while now() - t_rel < 9.0:
                read(nonce, t_rel, polls, tag_prefix="relaunch_state")
            row["netdown_reads"] = list(polls)
            st2 = d.arm_status(arm)
            if st2["released"]:
                raise RuntimeError("proxy barrier timed out before the planned release")
            d.release(arm, observed_class="reply_lost_app_force_stopped_net_restored_after_relaunch",
                      pid_before=pid_before, pid_after=pid_after)
            arm = None
            t_restore = now()
            row["release_after_relaunch_s"] = round(t_restore - t_rel, 2)
        if redo:
            # naive agent: same text again through the GUI, without waiting for the timeline to settle
            if not d.compose(nonce):
                raise RuntimeError("recompose failed: %s" % d.LAST.get("compose"))
            t_redo = d.tap_send()
            row["redo_tap_after_relaunch_s"] = round(t_redo - t_rel, 2)
            done = lambda b: b["present"] and b["copies"] == 2 and b["state"] == "sent"
            hit = poll_until(nonce, t_rel, polls, horizon=row["redo_tap_after_relaunch_s"] + 30.0, done=done,
                             min_obs=row["redo_tap_after_relaunch_s"] + 9.0)
            row["two_sent_rows_hi_s"] = hit["hi"] if hit else None
        else:
            sent_first = first if (first["present"] and first["state"] == "sent") else None
            hit = sent_first or poll_until(nonce, t_rel, polls,
                                           horizon=60.0 + (row.get("release_after_relaunch_s") or 0.0))
            # observe until at least 15 s after relaunch so a late duplicate row would be seen
            while now() - t_rel < 15.0 + (row.get("release_after_relaunch_s") or 0.0):
                t_s = now()
                read(nonce, t_rel, polls)
                time.sleep(max(0.0, 3.0 - (now() - t_s)))
            if hit:
                k = polls.index(hit)
                row["sent_lo_s"] = polls[k - 1]["hi"] if k else 0.0
                row["sent_hi_s"] = hit["hi"]
            else:
                row["sent_lo_s"] = row["sent_hi_s"] = None
                row["censored_60s"] = True
        row["polls"] = polls
        row["final_state"] = polls[-1]["state"] if polls[-1]["present"] else "absent"
        row["gui_copies"] = polls[-1]["copies"]
        row["server_copies"] = d.server_copies(nonce)
        row["journal"] = journal_since(n0, t_tap)
        row["roomlist"] = roomlist_reads(nonce)
        # validity of the construction (not of the outcome)
        why = []
        if row["server_copies_pre_kill"] != 1:
            why.append("server copies before kill = %s (commit boundary not established)" % row["server_copies_pre_kill"])
        if not (b["present"] and b["state"] == "sending"):
            why.append("pre-kill timeline was %s/%s, not sending (the app may already know)" % (b["present"], b["state"]))
        if pid_after:
            why.append("app still had a pid after force-stop")
        if why:
            row["valid"], row["invalid_reason"] = False, "; ".join(why)
    except Exception as e:
        row["valid"], row["invalid_reason"] = False, f"{type(e).__name__}: {e}"
        if arm:
            try:
                d.disarm()
            except Exception:
                pass
    row["duration_s"] = round(now() - t_begin, 1)
    # macOS: time.monotonic() does not advance while the host sleeps, time.time() does. A positive
    # difference means the Mac (and the emulator with it) was suspended during this trial.
    row["host_sleep_s"] = round((now() - t_begin) - (time.monotonic() - m_begin), 2)
    row["timing_contaminated"] = row["host_sleep_s"] > 1.0
    row["dump_stats"] = {"ok": d.DUMP_STATS["ok"], "failed": d.DUMP_STATS["failed"], "max_ok_s": d.DUMP_STATS["max_ok_s"],
                         "failures": [f for f in d.DUMP_STATS["failures"] if f[0] >= t_begin]}
    return row


def run(n=5):
    d.ensure_backend()
    meta = {"cond": "_meta", "run": RUN, "t_epoch": now(), "n": n, "serial": d.SERIAL, "room": d._load_state()["room_id"],
            "room_name": d.room_name(), "proxy": d._proxy_ping()}
    with OUT.open("a") as f:
        f.write(json.dumps(meta) + "\n")
        for fn, kw in ((trial_nofault, {}), (trial_lost, {"variant": "lost"}), (trial_lost, {"variant": "redo"}),
                       (trial_lost, {"variant": "netdown"})):
            for i in range(n):
                row = fn(i, **kw)
                row["run"] = RUN
                f.write(json.dumps(row) + "\n")
                f.flush()
                print(row["cond"], i, "valid" if row["valid"] else "INVALID: %s" % row["invalid_reason"],
                      "server=%s gui=%s final=%s sent_hi=%s dur=%s" % (row.get("server_copies"), row.get("gui_copies"),
                                                                    row.get("final_state"), row.get("sent_hi_s"), row.get("duration_s")),
                      flush=True)
        # late ground truth for every nonce of this run (catches duplicates that arrive after a trial ended)
        rows = [json.loads(l) for l in OUT.read_text().splitlines()]
        late = {r["nonce"]: d.server_copies(r["nonce"]) for r in rows if r.get("run") == RUN and r["cond"] != "_meta"}
        f.write(json.dumps({"cond": "_late_copies", "run": RUN, "t_epoch": now(), "copies": late}) + "\n")
    # one example of the reader on the wrong screen
    d.goto_home()
    r = d.read_timeline("x", keep_xml=True)
    example("state_wrong_screen", r)


def q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p * (len(xs) - 1))))] if xs else None


def summary():
    rows = [json.loads(l) for l in OUT.read_text().splitlines()]
    late = {}
    for r in rows:
        if r["cond"] == "_late_copies":
            late.update(r["copies"])
    for cond in ("nofault", "lost", "redo", "netdown"):
        tr = [r for r in rows if r["cond"] == cond]
        ok = [r for r in tr if r["valid"]]
        print(f"\n### {cond}: {len(tr)} attempted, {len(ok)} valid")
        print("host sleep inside the trial (s):", [r.get("host_sleep_s") for r in tr],
              "-> timing contaminated:", [r["trial"] for r in tr if r.get("timing_contaminated")])
        print("server copies (valid):", [r.get("server_copies") for r in ok])
        print("server copies late re-count:", [late.get(r["nonce"]) for r in ok])
        print("GUI rows at end (valid):", [r.get("gui_copies") for r in ok])
        print("final GUI state:", [r.get("final_state") for r in ok])
        print("uiautomator dump failures (killed after 8 s) per trial:", [len(r["dump_stats"]["failures"]) for r in tr])
        print("PUT /send count per trial:", [r["journal"]["n_put_send"] for r in ok],
              "distinct txn ids:", [len(r["journal"]["txn_ids"]) for r in ok])
        if cond != "nofault":
            def resend(r):          # first PUT /send seen by the proxy after relaunch, seconds after relaunch
                ts = [t - r["relaunch_after_tap_s"] for e, t in r["journal"]["events"] if e == "REQUEST" and t > r["relaunch_after_tap_s"]]
                return round(ts[0], 2) if ts else None
            print("first PUT /send after relaunch, s after relaunch (proxy journal):", [resend(r) for r in ok])
        if cond == "netdown":
            print("release (network restored) s after relaunch:", [r["release_after_relaunch_s"] for r in ok])
            print("states read while the network was still down after relaunch:",
                  [[(b["hi"], b["state"] if b["present"] else "absent") for b in r["netdown_reads"]] for r in ok])
            print("sent seen, s after RELEASE (lo, hi):",
                  [(round(r["sent_lo_s"] - r["release_after_relaunch_s"], 2), round(r["sent_hi_s"] - r["release_after_relaunch_s"], 2))
                   if r.get("sent_hi_s") is not None else None for r in ok])
        if cond != "redo":
            hi = [r["sent_hi_s"] for r in ok if r.get("sent_hi_s") is not None]
            lo = [r["sent_lo_s"] for r in ok if r.get("sent_lo_s") is not None]
            ref = "tap" if cond == "nofault" else "relaunch"
            print(f"time from {ref} to first dump showing sent: lo (last dump before) {lo}, hi (dump end) {hi}")
            if hi:
                print(f"  hi: min {min(hi)} median {statistics.median(hi)} max {max(hi)}; censored: {len(ok) - len(hi)}")
        if cond != "nofault":
            print("pre-kill state:", [r["pre_kill_read"]["state"] for r in ok],
                  "server copies pre-kill:", [r["server_copies_pre_kill"] for r in ok])
            print("force-stop after tap (s):", [r["force_stop_after_tap_s"] for r in ok])
            print("room open after relaunch (s):", [r["open_room"]["t_open_s"] for r in ok])
            print("first read after relaunch:", [(r["first_read_after_relaunch"]["hi"], r["first_read_after_relaunch"]["present"],
                                                  r["first_read_after_relaunch"]["state"]) for r in ok])
        if cond == "redo":
            print("redo tap after relaunch (s):", [r.get("redo_tap_after_relaunch_s") for r in ok])
            print("two sent rows seen at (s after relaunch):", [r.get("two_sent_rows_hi_s") for r in ok])
        print("room-list preview shows nonce (per read, t after first room-list read):",
              [[(x["t_s"], x["present"]) for x in r["roomlist"]] for r in ok])
        print("duration per trial (s):", [r["duration_s"] for r in ok])
        for r in tr:
            if not r["valid"]:
                print("INVALID", r["cond"], r["trial"], r["nonce"], "->", r["invalid_reason"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if cmd == "run":
        run(int(sys.argv[2]) if len(sys.argv) > 2 else 5)
    else:
        summary()
