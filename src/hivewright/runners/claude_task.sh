#!/usr/bin/env bash
# Run one bounded headless Claude Code subtask (claude -p) - coordinator 2026-11-30, Owner request:
# "run in --dangerously-skip-permissions and make sure they know their allowed folders; they are on a huge scientific
#  server, so they need to watch out". Not a sub-agent of the main session: independent process, same Claude plan usage.
# Usage: claude_task.sh <task_id> <prompt_file> [--model fable|opus|sonnet|haiku] [--write-dir <extra dir>]...
# Output in claude_tasks/<task_id>/: prompt.md, final.md (last message), result.json, stderr.log, exit_code.
# Concurrency gate: at most CLAUDE_TASK_MAX (default 15) running at once; waits up to 2 h for a slot, then exit 75.
# Queue through the job runner, e.g.
#   python3 agent_sync.py job add --id ct-<task> --owner coordinator --notify coordinator --cwd $PWD \
#     --authorized-by "..." -- bash claude_task.sh <task> prompts/<task>.md --model fable
set -uo pipefail
id=$1; prompt=$2; shift 2
model=opus; extra=()
while [ $# -gt 0 ]; do case "$1" in
  --model) model=$2; shift 2 ;;
  --write-dir) extra+=("$2"); shift 2 ;;
  *) echo "unknown arg $1" >&2; exit 2 ;; esac; done
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; I="$(python3 "$B/hw_config.py" instance)"
here=$I; out=$here/claude_tasks/$id; mkdir -p "$out"
export PATH=$HOME/.local/bin:$PATH
[ -s "$prompt" ] || { echo "missing prompt $prompt" >&2; exit 2; }
# slot gate (running markers, stale ones from dead pids are ignored)
max=${CLAUDE_TASK_MAX:-$(cat "$here/claude_tasks/.max" 2>/dev/null || echo 15)}; slots=$here/claude_tasks/.running; mkdir -p "$slots"
deadline=$(( $(date +%s) + 7200 ))
while :; do
  n=0; for f in "$slots"/*; do [ -e "$f" ] || continue; p=$(cat "$f" 2>/dev/null); if kill -0 "$p" 2>/dev/null; then n=$((n+1)); else rm -f "$f"; fi; done
  [ "$n" -lt "$max" ] && break
  [ "$(date +%s)" -gt "$deadline" ] && { echo "SKIPPED: no claude_task slot within 2 h ($n/$max running)" > "$out/final.md"; echo 75 > "$out/exit_code"; exit 75; }
  sleep 30
done
echo $$ > "$slots/$id"; trap 'rm -f "$slots/$id"' EXIT
wd=""; for d in "${extra[@]:-}"; do [ -n "$d" ] && wd+="  - $d"$'\n'; done
{ python3 "$B/hw_config.py" preamble claude_task "$id" "$out" "$wd" ""
  cat "$prompt"; } > "$out/prompt.md"
cd "$out"
claude -p --dangerously-skip-permissions --model "$model" --output-format json < "$out/prompt.md" \
  > "$out/result.json" 2> "$out/stderr.log"
rc=$?; echo $rc > "$out/exit_code"
python3 - "$out/result.json" "$out/final.md" <<'PY' 2>>"$out/stderr.log"
import json, sys
try:
    d = json.load(open(sys.argv[1]))
    open(sys.argv[2], "w").write(str(d.get("result", "")) + "\n")
    print("usage:", d.get("usage"), "cost_usd:", d.get("total_cost_usd"), "turns:", d.get("num_turns"), file=sys.stderr)
except Exception as e:
    open(sys.argv[2], "w").write(f"CLAUDE TASK FAILED (exit see exit_code): {e}\n")
PY
exit $rc
