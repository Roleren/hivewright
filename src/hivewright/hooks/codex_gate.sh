#!/usr/bin/env bash
# coordinator 2026-11-28: block until codex_quota.py reports available (used between chained Codex jobs).
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; cd "$B"
until python3 codex_quota.py >/dev/null 2>&1; do sleep 600; done
