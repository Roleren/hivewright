#!/usr/bin/env bash
# api_task.sh - INSTALLED 2026-12-02 (Owner w68 decision 4: "25 a day without asking me"): one bounded headless Claude Code task (claude -p)
# billed to the owner's PREPAID Anthropic API credit instead of the Ultra subscription. Same layout as codex_task.sh /
# claude_task.sh so the same watchers work. Plan: postclear_and_api_20261202/PLAN.md (part 2).
#
# Usage: api_task.sh <task_id> <prompt_file> [--model haiku|sonnet|opus|<full id>] [--max-usd N] [--write-dir D]...
# Output in agent_sync/api_tasks/<task_id>/: prompt.md, events.jsonl (stream-json, grows while it works = progress),
#   final.md (result text), result.json (the final result event), progress.log (start/end/cost lines), exit_code.
# Exit codes: 0 ok, 1 task error, 2 usage, 3 no key, 4 refused by a cost guard (final.md says which), 75 no slot.
# Cost guards: api_guard.py (shared with claude_api.sh and tick.py), all on ~/.config/claude_api/ledger.tsv:
#   per run   --max-usd (default 2; claude stops itself at the budget)
#   per day   API_DAY_CAP_USD (default 25) summed over today's UTC ledger lines
#   credit    ~/.config/claude_api/credit.json {"balance_usd": 252, "as_of": "...", "ledger_at_as_of": <ledger total then>}
#             refuse when spent since as_of + this run's cap >= API_STOP_FRAC (default 0.80) x balance_usd
# Queue through the job runner (it is a long job when the prompt is), e.g.
#   python3 agent_sync.py job add --id api-<task> --owner coordinator --notify coordinator --cwd $PWD \
#     --authorized-by "..." -- bash api_task.sh <task> prompts/<task>.md --model sonnet --max-usd 3
# Key: only ~/.config/claude_api/key (600), passed to the one claude process; never exported, printed or logged.
# Test hooks: CLAUDE_API_DIR (default ~/.config/claude_api), API_TASK_DRYRUN=1 (stop after the guard, no API call),
# API_TASKS_DIR (default agent_sync/api_tasks).
set -uo pipefail
id=${1:?task id}; prompt=${2:?prompt file}; shift 2
model=sonnet; maxusd=2; extra=()
while [ $# -gt 0 ]; do case "$1" in
  --model) model=$2; shift 2 ;; --max-usd) maxusd=$2; shift 2 ;; --write-dir) extra+=("$2"); shift 2 ;;
  *) echo "unknown arg $1" >&2; exit 2 ;; esac; done
case "$model" in haiku) model=claude-haiku-5-5 ;; sonnet) model=claude-sonnet-5-5 ;; opus) model=claude-opus-5-5 ;; esac
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; I="$(python3 "$B/hw_config.py" instance)"
here=$B; out=${API_TASKS_DIR:-$I/api_tasks}/$id; mkdir -p "$out"
CAD=${CLAUDE_API_DIR:-$HOME/.config/claude_api}; KEYF=$CAD/key; LEDGER=$CAD/ledger.tsv
export PATH=$HOME/.local/bin:$PATH
log() { echo "$(date -u +%FT%TZ) $*" >> "$out/progress.log"; }
refuse() { echo "REFUSED: $*" > "$out/final.md"; echo 4 > "$out/exit_code"; log "REFUSED $*"; echo "REFUSED: $*" >&2; exit 4; }
[ -s "$prompt" ] || { echo "missing prompt $prompt" >&2; exit 2; }
[ -s "$KEYF" ] || { echo "no key at $KEYF" >&2; exit 3; }
touch "$LEDGER"; chmod 600 "$LEDGER"
# ---- cost guards (shared api_guard.py: day cap, credit stop; python, no jq on this server)
guard=$(CLAUDE_API_DIR="$CAD" python3 "$here/api_guard.py" check "$maxusd")
[[ $guard == OK* ]] || refuse "${guard#FAIL }"
log "START model=$model max_usd=$maxusd $guard"
if [ "${API_TASK_DRYRUN:-0}" = 1 ]; then log "DRYRUN: guard passed, no API call"; echo "DRYRUN $guard"; echo 0 > "$out/exit_code"; exit 0; fi
wd=""; for d in "${extra[@]:-}"; do [ -n "$d" ] && wd+="  - $d"$'\n'; done
{ python3 "$B/hw_config.py" preamble api_task "$id" "$out" "$wd" "$maxusd"
  cat "$prompt"; } > "$out/prompt.md"
cd "$out"
ANTHROPIC_API_KEY=$(cat "$KEYF") claude -p --model "$model" --max-budget-usd "$maxusd" \
  --settings '{"disableAllHooks": true}' --dangerously-skip-permissions \
  --output-format stream-json --verbose < "$out/prompt.md" > "$out/events.jsonl" 2> "$out/stderr.log"
rc=$?
python3 - "$out" "$LEDGER" "$model" "$id" <<'PY'
import json, sys, datetime, os
out, led, model, tid = sys.argv[1:5]
res = src = None
for l in open(os.path.join(out, "events.jsonl")):
    try: d = json.loads(l)
    except Exception: continue
    if d.get("type") == "system" and d.get("subtype") == "init": src = d.get("apiKeySource")
    if d.get("type") == "result": res = d
if not res:
    open(os.path.join(out, "final.md"), "w").write("API TASK FAILED: no result event (see stderr.log)\n"); sys.exit(1)
json.dump(res, open(os.path.join(out, "result.json"), "w"), indent=1)
open(os.path.join(out, "final.md"), "w").write(str(res.get("result", "")) + "\n")
cost = float(res.get("total_cost_usd") or 0)
with open(led, "a") as f:   # same columns as claude_api.sh
    f.write("\t".join([datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), f"{cost:.4f}", model, out,
                       str(res.get("session_id", "")), f"api_task {tid}"]) + "\n")
with open(os.path.join(out, "progress.log"), "a") as f:
    f.write(f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ} END cost=${cost:.4f} auth={src} "
            f"turns={res.get('num_turns')} error={res.get('is_error')}\n")
if src != "ANTHROPIC_API_KEY":
    print(f"WARNING: auth source was {src}, not the API key", file=sys.stderr)
sys.exit(1 if res.get("is_error") else 0)
PY
prc=$?; [ $rc -eq 0 ] && rc=$prc
echo $rc > "$out/exit_code"; exit $rc
