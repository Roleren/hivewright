#!/usr/bin/env bash
# claude_api.sh — run headless Claude Code (`claude -p`) billed to the owner's prepaid Anthropic API credit
# (set up 2026-11-28 at the owner's request). The key lives ONLY in ~/.config/claude_api/key (mode 600);
# never copy it into scripts, logs, notes, Discord, hivemind or git.
#
# Usage: claude_api.sh [--cwd DIR] [--max-usd N] [--model M] "prompt" [extra claude args...]
#   default cwd   <instance_dir>/api_runs (no project hooks there)
#   default model claude-opus-5-5; per-call cap --max-usd (default 5)
#   guards        (2026-12-02, Owner w68) api_guard.py check <max-usd>, shared with api_task.sh: day cap API_DAY_CAP_USD
#                 (default 25 USD, UTC day) and stop at API_STOP_FRAC (0.80) of ~/.config/claude_api/credit.json balance.
#                 The old 110 USD ledger-total cap is superseded by credit.json; CLAUDE_API_TOTAL_CAP stays as a
#                 backstop, default raised to 1000. Test hooks: CLAUDE_API_DIR, CLAUDE_API_DRYRUN=1 (stop after guards).
# Ledger: ~/.config/claude_api/ledger.tsv (utc, cost_usd, model, cwd, session_id, first 80 chars of prompt)
# Prints the result text to stdout; full JSON goes to <cwd>/claude_api_<utc>.json
set -euo pipefail
CAD=${CLAUDE_API_DIR:-$HOME/.config/claude_api}; KEYF=$CAD/key; LEDGER=$CAD/ledger.tsv
CWD=$(python3 "$(dirname "$(readlink -f "$0")")/../hw_config.py" instance)/api_runs; MAXUSD=5; MODEL=claude-opus-5-5
TOTAL_CAP=${CLAUDE_API_TOTAL_CAP:-1000}
while [[ $# -gt 0 ]]; do case "$1" in
  --cwd) CWD="$2"; shift 2;; --max-usd) MAXUSD="$2"; shift 2;; --model) MODEL="$2"; shift 2;; *) break;; esac; done
[[ $# -ge 1 ]] || { sed -n 2,15p "$0"; exit 2; }
PROMPT="$1"; shift
[[ -s $KEYF ]] || { echo "no key at $KEYF" >&2; exit 3; }
mkdir -p "$CWD"; touch "$LEDGER"; chmod 600 "$LEDGER"
SPENT=$(awk -F'\t' '{s+=$2} END{printf "%.4f", s+0}' "$LEDGER")
if awk -v s="$SPENT" -v c="$TOTAL_CAP" 'BEGIN{exit !(s>=c)}'; then
  echo "REFUSED: ledger total \$$SPENT >= cap \$$TOTAL_CAP" >&2; exit 4; fi
GUARD=$(CLAUDE_API_DIR="$CAD" python3 "$(dirname "$(readlink -f "$0")")/api_guard.py" check "$MAXUSD") || true
[[ $GUARD == OK* ]] || { echo "REFUSED: ${GUARD#FAIL }" >&2; exit 4; }
echo "[claude_api guard: $GUARD]" >&2
[[ ${CLAUDE_API_DRYRUN:-0} == 1 ]] && { echo "DRYRUN: guards passed, no API call" >&2; exit 0; }
TS=$(date -u +%Y%m%dT%H%M%SZ); OUT="$CWD/claude_api_$TS.json"
cd "$CWD"
ANTHROPIC_API_KEY=$(cat "$KEYF") claude -p "$PROMPT" --model "$MODEL" --max-budget-usd "$MAXUSD" \
  --settings '{"disableAllHooks": true}' --output-format json "$@" > "$OUT" || true
python3 - "$OUT" "$LEDGER" "$MODEL" "$CWD" "$PROMPT" <<'EOF'
import json, sys, datetime
out, ledger, model, cwd, prompt = sys.argv[1:6]
try:
    d = json.load(open(out))
except Exception as e:
    print(f"claude_api.sh: could not parse {out}: {e}", file=sys.stderr); sys.exit(5)
cost = float(d.get("total_cost_usd") or 0)
with open(ledger, "a") as f:
    f.write("\t".join([datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), f"{cost:.4f}", model, cwd,
                       str(d.get("session_id", "")), prompt[:80].replace("\t", " ").replace("\n", " ")]) + "\n")
print(d.get("result", ""))
print(f"[claude_api: ${cost:.4f} this call; json {out}]", file=sys.stderr)
sys.exit(1 if d.get("is_error") else 0)
EOF
