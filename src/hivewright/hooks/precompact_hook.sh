#!/bin/bash
# PreCompact hook (safety net for an auto-compaction near 1M; wake plan 2026-12-01). Saves the same state as before a
# /clear: board reconciled, HANDOFF.md written, state/clear_ready.json with live sub-agents and the owner's last messages.
# Silent, always exit 0: it must never block or delay a compaction. SessionStart (matcher compact) re-injects the rest.
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
cat >/dev/null 2>&1
timeout 20 python3 "$B/clear_path.py" pre --note "auto-compaction at $(date -u +%H:%M) UTC: rules were re-injected verbatim; ask Owner for /clear at the next quiet moment" >> "$ST/precompact_hook.log" 2>&1
exit 0
