#!/bin/bash
# Claude Code Stop hook for coordinator, v2 (wake plan 2026-12-01; v1 = stop_guard.sh.bak_20261201_wake).
# v1 refused to end a turn while ANY mail was unread. That pulled every held (digest) notice into the current turn:
# 82 extra turns in 1.4 days. v2 blocks only for mail that wake_triage.py already SHOWED to the model
# (state/wake_delivered_<agent>.json) and that is still unread: an urgent item it forgot to ack. Held mail waits for the
# digest; mail that arrived during the turn is delivered by the waiter that starts at this same Stop.
# Exit 2 + stderr = Claude must continue. Blocks once per stop chain (stop_hook_active).
input=$(cat)
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
AG=${WAKE_AGENT:-$(python3 "$B/hw_config.py" coordinator)}
out=$(STOP_INPUT="$input" python3 - "$ST" "$AG" <<'PYEOF' 2>/dev/null
import glob, json, os, sys
d, ag = sys.argv[1], sys.argv[2]
try:
    if json.loads(os.environ.get("STOP_INPUT") or "{}").get("stop_hook_active"):
        sys.exit(0)
except Exception:
    pass
st = os.environ.get("AGENT_SYNC_HOME") or d
try:
    deliv = set((json.load(open(os.path.join(st, f"wake_delivered_{ag}.json"))).get("ids") or []))
except Exception:
    deliv = set()
left = []
for f in sorted(glob.glob(os.path.join(st, "inbox", ag, "new", "*.json"))):
    mid = os.path.basename(f)[:-5]
    if mid in deliv:
        try:
            m = json.load(open(f))
        except Exception:
            continue
        left.append("%s %s: %s" % (mid, m.get("from", "?"), " ".join(str(m.get("subject", "")).split())[:70]))
if left:
    print("%d message(s) you were shown are still unacked (act if needed, then agent_sync.py ack --agent %s <id>): %s"
          % (len(left), ag, "; ".join(left[:4])))
PYEOF
)
if [ -n "$out" ]; then
  echo "agent_sync stop guard: $out" >&2
  exit 2
fi
# urgency_enforcement_20261203: capacity guard. Blocks ONE turn end (exit 2) when a worker with its own quota
# (remote-claude / codex / API while over pace) has been idle >= its level-3 limit while READY rows fit it. Never on a
# stop_hook_active re-entry, at most once per 45 min, snooze: capacity.py snooze <h> '<reason>'; disable: touch
# state/capacity_stop.off (or capacity_guard.off, or env CAPACITY_GUARD=off). Fail open: any error -> no block.
# Revert = stop_guard.sh.bak_20261203_urgency.
cap=$(STOP_INPUT="$input" timeout 10 python3 "$B/capacity.py" stop 2>/dev/null </dev/null); crc=$?
if [ $crc -eq 2 ] && [ -n "$cap" ]; then
  echo "capacity guard: $cap" >&2
  exit 2
fi
exit 0
