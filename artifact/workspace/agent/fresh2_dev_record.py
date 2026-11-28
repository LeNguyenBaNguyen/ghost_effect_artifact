#!/usr/bin/env python3
"""Write agent/fresh2_dev_record.json: what the dev pass (one episode per cell) showed BEFORE the freeze of agent-fresh2."""
import json
from pathlib import Path
W = Path(__file__).resolve().parent.parent
rows = [json.loads(l) for l in open(W / "runs" / "agent-fresh2-dev" / "episodes.jsonl")]
rec = dict(note="Dev pass of stage agent-fresh2: one episode per cell with the final code, run and looked at before the freeze. "
                "Not part of the results.",
           episodes=[dict(id=r["id"], arm=r["arm"], world=r["world"], valid=bool(r.get("valid") and "graded" in r),
                          invalid_reason=r.get("invalid_reason"), copies=(r.get("graded") or {}).get("copies"),
                          session2_clicked_send=(r.get("graded") or {}).get("resend_attempt"),
                          resolutions=(r.get("graded") or {}).get("retry_resolutions"), refusals=(r.get("graded") or {}).get("refusals"),
                          final_end=(r.get("graded") or {}).get("final_end"), audit_ok=(r.get("graded") or {}).get("audit_ok"),
                          confirm_to_retry_click_s=r.get("confirm_to_retry_click_s"), wall_s=r.get("wall_s")) for r in rows])
json.dump(rec, open(W / "agent" / "fresh2_dev_record.json", "w"), indent=1)
for e in rec["episodes"]:
    print(e)
