#!/usr/bin/env python3
"""Codex (ChatGPT plan) quota status from the local Codex session logs - no API call, no tokens (coordinator 2026-11-12).

Reads the newest rate_limits record (5 h "primary" and weekly "secondary" windows) and any "usage limit" error from
~/.codex/sessions. Interactive Codex and codex_task.sh share this quota, so an exhausted window means: codex-worker will not
answer messages and subtasks cannot run until the reset.
A manual quota reset is not visible until a new Codex call logs a record: probe with
`codex exec --skip-git-repo-check "Reply OK."` (~3k tokens), then rerun this script.
Usage: codex_quota.py [--json]     exit 0 = available, 3 = exhausted (until the printed UTC time), 4 = unknown
"""
import glob, json, os, re, sys, time
from datetime import datetime, timezone

files = sorted(glob.glob(os.path.expanduser("~/.codex/sessions/*/*/*/*.jsonl")), key=os.path.getmtime)[-8:]
best, err = None, None
for f in files:
    for line in open(f, errors="replace"):
        if '"rate_limits"' not in line and "usage limit" not in line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        ts = d.get("timestamp", "")
        p = d.get("payload") or {}
        rl = p.get("rate_limits") if isinstance(p, dict) else None
        if rl and rl.get("primary") and (best is None or ts > best[0]):
            best = (ts, rl)
        if "usage limit" in line and (err is None or ts >= err[0] if ts else True):
            m = re.search(r"try again at ([^.\"]+)", line)
            err = (ts or "", m.group(1) if m else "")
now = time.time()
out = {"status": "unknown", "checked_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")}
if best:
    pr, se = best[1]["primary"], best[1].get("secondary") or {}
    reset = pr.get("resets_at") or 0
    out.update(five_hour_used_pct=pr.get("used_percent"), weekly_used_pct=se.get("used_percent"), record_utc=best[0][:16],
               five_hour_resets_utc=datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%d %H:%M") if reset else None,
               weekly_resets_utc=datetime.fromtimestamp(se["resets_at"], timezone.utc).strftime("%Y-%m-%d %H:%M") if se.get("resets_at") else None)
    exhausted = (pr.get("used_percent", 0) >= 99 and reset > now) or (se.get("used_percent", 0) >= 99 and (se.get("resets_at") or 0) > now)
    out["status"] = "exhausted" if exhausted else "available"
    if exhausted and se.get("used_percent", 0) >= 99:
        out["five_hour_resets_utc"] = datetime.fromtimestamp(se["resets_at"], timezone.utc).strftime("%Y-%m-%d %H:%M") + " (weekly)"
if err and out["status"] != "exhausted" and best and err[0] > best[0] and (best[1]["primary"].get("resets_at") or 0) > now:
    out["status"] = "exhausted"   # a limit error newer than the last usage record, before the known reset
if "--json" in sys.argv:
    print(json.dumps(out))
else:
    print(f"codex quota: {out['status']}" + (f" until {out.get('five_hour_resets_utc')} UTC" if out["status"] == "exhausted" else "")
          + f" | 5h used {out.get('five_hour_used_pct')}% (resets {out.get('five_hour_resets_utc')}Z) | weekly used {out.get('weekly_used_pct')}% (resets {out.get('weekly_resets_utc')}Z) (record {out.get('record_utc')} UTC)")
sys.exit({"available": 0, "exhausted": 3}.get(out["status"], 4))
