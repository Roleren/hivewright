#!/bin/bash
# (v3 text 2026-12-01: digest items are acked by code; revert = hook_waiter2.sh.bak_20261201_wake)
# Self-re-arming inbox waiter v2 (token plan 2026-11-30, point 4): same as hook_waiter.sh (kept; revert = point
# settings.local.json back to it) but the watcher is wake_triage.py (auto-ack info/usage/presence-resolved, coalesce
# other mail up to 10 min, Discord + NEEDS-ACK alerts immediate, capped text) and recall is recall_hook.py (diet;
# skipped when the wake holds only job/presence notices). Same lock file as v1, so v1 and v2 never run together.
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
AG=${WAKE_AGENT:-$(python3 "$B/hw_config.py" coordinator)}
exec 9>"$ST/claude_hook_waiter_$AG.lock"
if ! flock -n 9; then echo "$(date -u +%FT%TZ) waiter2 skipped: lock held by pid $(cat "$ST/claude_hook_waiter_$AG.pid" 2>/dev/null)" >> "$ST/claude_hook_waiter_$AG.log"; exit 0; fi
echo $$ > "$ST/claude_hook_waiter_$AG.pid"
cd "$B" || exit 0
HOOK_SESSION_ID=$(timeout 2 cat 2>/dev/null | python3 -c 'import json,sys
try: print(json.load(sys.stdin).get("session_id",""))
except Exception: print("")' 2>/dev/null)
export HOOK_SESSION_ID
echo "$(date -u +%FT%TZ) waiter2 start pid $$" >> "$ST/claude_hook_waiter_$AG.log"
out=$(python3 -u wake_triage.py "$AG" "${WAKE_POLL:-15}" 2>&1); trc=$?
if [ $trc -ne 0 ]; then   # triage crashed: never lose a wake, fall back to the v1 watcher (unchanged claude_wake_watch.py)
  echo "$(date -u +%FT%TZ) waiter2: wake_triage rc=$trc (${out:0:300}); falling back to claude_wake_watch.py" >> "$ST/claude_hook_waiter_$AG.log"
  out=$(python3 -u claude_wake_watch.py "$AG" "${WAKE_POLL:-15}" 2>&1)
fi
echo "$(date -u +%FT%TZ) waiter2 wake: ${out:0:200}" >> "$ST/claude_hook_waiter_$AG.log"
[ -z "$out" ] && { echo "$(date -u +%FT%TZ) waiter2 exited with no output (watcher crashed?)" >> "$ST/claude_hook_waiter_$AG.log"; exit 0; }
rc=""
if [ "${out:0:10}" = "#JOBS_ONLY" ]; then
  out=${out#\#JOBS_ONLY$'\n'}
else
  rc=$(timeout 30 python3 "$B/recall_hook.py" wake "${out:0:600}" 2>/dev/null)
fi
out=${out:0:12000}   # safety cap only: wake_triage caps itself (3000 chars + verified Discord text in full)
printf 'agent_sync inbox (woken by hook): %s\nDigest items are already acked by code; ack only NEEDS-ACK and Discord items (agent_sync.py ack).\n%s\n' "$out" "$rc" >&2
exit 2
