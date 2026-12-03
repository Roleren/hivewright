#!/usr/bin/env bash
# Run one bounded Codex subtask in a fresh, non-interactive session (codex exec) - coordinator 2026-11-12, Owner request.
# Usage: codex_task.sh <task_id> <prompt_file> [read-only|write|paper] [--network]   (CODEX_EFFORT=low|medium|high, default low)
#   read-only (default): Codex can read the server but write nothing.
#   write: Codex can write only inside its task folder codex_tasks/<task_id>/ (its working directory).
#   --network: allow network (GEO/ENA/paper lookups).
# Output in codex_tasks/<task_id>/: prompt.md, final.md (Codex's last message), events.jsonl, stderr.log, exit_code.
# Exit 75 (final.md 'SKIPPED: codex quota exhausted until ...') when codex_quota.py reports the shared quota used up.
# Queue it through the job runner, e.g.
#   python3 agent_sync.py job add --id codex-<task> --owner coordinator --notify coordinator --cwd $PWD \
#     --authorized-by "..." -- bash codex_task.sh <task> prompts/<task>.md read-only
set -uo pipefail
id=$1; prompt=$2; mode=${3:-read-only}; net=${4:-}
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; I="$(python3 "$B/hw_config.py" instance)"
here=$B; out=$I/codex_tasks/$id; mkdir -p "$out"
export PATH=$HOME/.local/bin:$PATH
# quota gate: no Codex call (and no tokens) while the shared ChatGPT 5 h / weekly window is exhausted
q=$(python3 "$here/codex_quota.py"); qrc=$?
if [[ $qrc -eq 3 ]]; then
  echo "SKIPPED: $q" > "$out/final.md"; echo 75 > "$out/exit_code"; echo "$q" >&2; exit 75
fi
{ python3 "$B/hw_config.py" preamble codex_task "$id" "$out" "" ""
  cat "$prompt"; } > "$out/prompt.md"
# extra mode: [runners].codex_extra_mode_file replaces the "write" rule with a site-specific one (e.g. a shared repo with
# its own AGENTS.md rules). Not configured = the mode is refused.
if [[ "$mode" == paper ]]; then
  xf=$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import hw_config as C; print(C.get("runners", "codex_extra_mode_file", ""))' "$B")
  [[ -s "$xf" ]] || { echo "paper mode needs [runners].codex_extra_mode_file" >&2; exit 2; }
  cat "$xf" >> "$out/prompt.md"
fi
# bubblewrap cannot mount in this container (bwrap: Failed to mount tmpfs), so the Codex sandbox cannot run commands.
# Read-only / own-folder limits are prompt rules, not enforced.
case "$mode" in
  read-only|write|paper) sb=(--sandbox danger-full-access --ask-for-approval never) ;;
  *) echo "mode must be read-only, write or paper" >&2; exit 2 ;;
esac
cfg=(-c model_reasoning_effort="\"${CODEX_EFFORT:-low}\"")
[[ "$net" == --network ]] && cfg+=(-c sandbox_workspace_write.network_access=true)
cd "$out"
codex "${sb[@]}" exec "${cfg[@]}" --skip-git-repo-check -C "$out" -o "$out/final.md" --json - < "$out/prompt.md" \
  > "$out/events.jsonl" 2> "$out/stderr.log"
rc=$?; echo $rc > "$out/exit_code"
if [[ ! -s "$out/final.md" ]]; then   # failed run: put the error where the answer would be
  { echo "CODEX TASK FAILED (exit $rc)"; grep -o '"message":"[^"]*"' "$out/events.jsonl" | tail -1; } > "$out/final.md"
fi
python3 - "$out/events.jsonl" <<'PY' >> "$out/stderr.log" 2>/dev/null || true
import json, sys
last = None
for l in open(sys.argv[1]):
    try: d = json.loads(l)
    except Exception: continue
    if d.get("type") in ("turn.completed",) and d.get("usage"): last = d["usage"]
print("usage:", last)
PY
exit $rc
