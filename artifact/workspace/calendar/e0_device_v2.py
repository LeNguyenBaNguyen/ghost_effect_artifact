#!/usr/bin/env python3
"""E0 on the device, repeated on the hardened runtime (runtime-v2) with two of its recovery hooks added to H2.
Unchanged otherwise from e0_device.py. Records gain t_start. Original text: E0 on the device: the controller process is SIGKILLed at a gateway hook during dispatch, and again at a hook during
recovery; a third, fresh process finishes. Goal `local`, no network fault. Checks at the end: exactly one event on
the device, the store's invariants (gx.audit) against the taps the device received, and the final status.

  python3 calendar/e0_device.py --rig A --part 0 --parts 4 [--reps 2]
"""
import argparse, json, os, subprocess, sys, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
W = HERE.parent
sys.path.insert(0, str(W / "runtime-v2")); sys.path.insert(0, str(HERE))
from gx import Store, Gateway, run  # noqa: E402
from gx.audit import audit  # noqa: E402
from rig import Rig  # noqa: E402
from adapter import CalendarAdapter  # noqa: E402
from campaign import RIGS, POLICIES, truth  # noqa: E402

H1 = ("before_permit_commit", "after_permit_commit_before_tap", "after_tap_before_observation")
H2 = ("none", "between_observations", "before_status_commit", "after_status_commit", "after_reading_before_authority", "after_reissue_permit_before_dispatch")
ap = argparse.ArgumentParser(); ap.add_argument("--rig", default="A"); ap.add_argument("--part", type=int, default=0)
ap.add_argument("--parts", type=int, default=1); ap.add_argument("--reps", type=int, default=2)
a = ap.parse_args()
serial, backend = RIGS[a.rig]
rig = Rig(serial, backend); rig.redirect()
out = W / "runs" / "e0-device-v2"; out.mkdir(parents=True, exist_ok=True)
combos = [(h1, h2, r) for r in range(a.reps) for h1 in H1 for h2 in H2]
for i, (h1, h2, rep) in enumerate(combos):
    if i % a.parts != a.part:
        continue
    eid = "e0dev-%02d-%s-%s-r%d" % (i, h1, h2, rep)
    d = out / eid
    if d.exists():
        continue
    d.mkdir()
    rig.wake(); rig.reset_scheduler(); rig.cleanup(accounts=("alice", "mirror"))
    title = "gx:E%05d" % (int(time.time() * 10) % 100000); begin = int((time.time() + 7200) * 1000) // 60000 * 60000
    db, journal = str(d / "effects.db"), str(d / "taps.jsonl")
    base = [sys.executable, str(HERE / "e0_child_v2.py"), "--db", db, "--serial", serial, "--backend", backend, "--title", title,
            "--begin", str(begin), "--journal", journal, "--task", eid]
    rec = dict(id=eid, h1=h1, h2=h2, rig=serial, title=title, t_start=time.time(), gx_version=__import__("gx").__version__)
    p1 = subprocess.run(base + ["--phase", "1", "--hook", h1], capture_output=True, text=True, timeout=180)
    rec["phase1_returncode"] = p1.returncode                    # -9 means the SIGKILL landed
    time.sleep(2.5)
    rec["truth_after_kill1"] = truth(rig, title)
    p2 = subprocess.run(base + ["--phase", "2", "--hook", h2], capture_output=True, text=True, timeout=300)
    rec["phase2_returncode"] = p2.returncode
    rec["phase2_out"] = p2.stdout.strip()[-400:]; rec["phase2_err"] = p2.stderr.strip()[-300:]
    time.sleep(1.5)
    # third process: this one. Reopen and finish with no hook.
    ad = CalendarAdapter(rig)
    taps_before = [json.loads(l) for l in open(journal)] if os.path.exists(journal) else []
    gw = Gateway(Store(db), ad)
    fin = []
    for e in gw.pending():
        if e["status"] == "PREPARED":
            ad.prepare_screen(dict(arguments=e["arguments"]))
            r = gw.dispatch(e["effect_id"]); fin.append(dict(dispatch=r.dispatched, reason=r.reason))
        t = run(POLICIES["local"], e["effect_id"], gateway=gw)
        fin.append(dict(status=t.status, reason=t.reason, reissued=t.reissued))
    effects = [dict(effect_id=e["effect_id"], status=e["status"], attempt=e["attempt"]) for e in
               [gw.effect(x["logical_id"]) for x in gw.store.db.execute("SELECT logical_id FROM effects").fetchall()]]
    taps = taps_before + [dict(effect_id=effects[0]["effect_id"], attempt=x["attempt"]) for x in ad.log if x["call"] == "dispatch"]
    gw.store.close()
    time.sleep(2)
    rec.update(phase3=fin, effects=effects, taps=taps, truth_final=truth(rig, title), audit=audit(db, taps))
    rec["ok"] = (rec["truth_final"]["own"] == 1 and rec["audit"]["ok"] and len(effects) == 1 and effects[0]["status"] == "CONFIRMED")
    with open(out / ("episodes-%s.jsonl" % a.rig), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    print(eid, "rc", rec["phase1_returncode"], rec["phase2_returncode"], "taps", len(taps), "own", rec["truth_final"]["own"],
          "status", effects[0]["status"] if effects else None, "audit", rec["audit"]["ok"], "OK" if rec["ok"] else "CHECK", flush=True)
