#!/bin/bash
# SubagentStop hook (board lead's hook 2; wake plan step 12): run the board reconciler when a sub-agent stops.
# Async, silent, debounced to one run per 60 s, ALWAYS exit 0 (exit 2 would stop sub-agents from ending their turn).
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
cat >/dev/null 2>&1
S="$ST/reconcile_hook.last"
now=$(date +%s); last=$(cat "$S" 2>/dev/null || echo 0)
[ $((now - last)) -lt 60 ] && exit 0
echo "$now" > "$S"
( sleep 20; timeout 40 python3 "$B/reconcile.py" --apply --brief >> "$ST/reconcile_hook.log" 2>&1 ) </dev/null >/dev/null 2>&1 &
exit 0
