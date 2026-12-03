#!/usr/bin/env bash
# coordinator 2026-11-28: wait (max 18 h) for a remote-claude review file, then for Codex quota.
f="$1"; for i in $(seq 108); do [ -s "$f" ] && break; sleep 600; done
exec "$(dirname "$0")/codex_gate.sh"
