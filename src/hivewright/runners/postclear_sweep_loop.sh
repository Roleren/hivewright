#!/bin/bash
# postclear_sweep_loop.sh - runner service job "process-sweep" (Owner w68 2026-12-02): every 30 min one token-free
# postclear_sweep.py --apply --digest run (stops only the AUTO waiter classes; never R, dev apps or runner jobs; sends
# ONE agent_sync alert to coordinator only when something was stopped or a REPORT finding is new).
# Interval: SWEEP_INTERVAL_S (default 1800). Disable: agent_sync.py job cancel process-sweep (owner coordinator), or
# touch state/postclear_sweep.STOP (the loop exits at its next wake), or POSTCLEAR_SWEEP=off in the job env.
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
STOPF=$ST/postclear_sweep.STOP
while [ ! -e "$STOPF" ]; do
  echo "=== $(date -u +%FT%TZ) sweep"
  timeout 120 python3 "$B/postclear_sweep.py" --apply --digest --no-status --max-lines 15
  sleep "${SWEEP_INTERVAL_S:-1800}"
done
echo "=== $(date -u +%FT%TZ) STOP file present: exit"
