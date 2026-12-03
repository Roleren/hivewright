#!/bin/bash
# Long-running Codex worker loop (coordinator 2026-11-13, Owner: "I don't want to start codex, you do").
# One fresh `codex exec` session per round (the board is the memory; a long single thread burned the quota on 2026-11-12).
# Between rounds: quota exhausted -> sleep until it is available; board STATUS says "waiting" -> up to 30 min, ended early
# when one of the agent's jobs finishes or a message arrives (checked every minute); else 5 min.
# Stop: touch codex_tasks/worker_<agent>/STOP (checked before every round). Runs under the job runner.
# Usage: codex_worker.sh <agent> <workspace> <prompt_file> [effort=medium]
agent=$1; ws=$2; prompt=$3; effort=${4:-medium}
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"; I="$(python3 "$B/hw_config.py" instance)"
ST="$(python3 "$B/hw_config.py" state_dir)"; here=$B
dir=$I/codex_tasks/worker_$agent; mkdir -p "$dir/rounds"
board=$I/TODO/$agent.md
while true; do
  [[ -f $dir/STOP ]] && { echo "$(date -u +%FT%TZ) STOP file, exiting"; exit 0; }
  q=$(python3 "$here/codex_quota.py"); rc=$?
  if [[ $rc -eq 3 ]]; then echo "$(date -u +%FT%TZ) $q"; sleep 900; continue; fi
  r=$dir/rounds/$(date -u +%Y%m%dT%H%M%SZ); mkdir -p "$r"
  echo "$(date -u +%FT%TZ) round start $r ($q)"
  t0=$(date +%s)
  codex --sandbox danger-full-access --ask-for-approval never exec -c model_reasoning_effort="\"$effort\"" \
    --skip-git-repo-check -C "$ws" -o "$r/final.md" --json - < "$prompt" > "$r/events.jsonl" 2> "$r/stderr.log"
  ec=$?
  echo "$(date -u +%FT%TZ) round end exit=$ec $(( ($(date +%s) - t0) / 60 )) min" | tee "$r/exit"
  if grep -qi "usage limit" "$r/final.md" "$r/stderr.log" 2>/dev/null; then sleep 900; continue; fi
  # waiting: sleep up to 30 min, but wake as soon as one of the agent's jobs finishes or a message arrives
  if grep -m1 "^STATUS:" "$board" | grep -qi "waiting"; then
    sig() { python3 "$here/agent_sync.py" job list 2>/dev/null | grep "owner=$agent" | grep -cE " (done|failed|cancelled) "
            ls "$ST/inbox/$agent/new" 2>/dev/null | wc -l; }
    s0=$(sig)
    for _ in $(seq 30); do sleep 60; [[ "$(sig)" != "$s0" ]] && { echo "$(date -u +%FT%TZ) woke early: job finished or message"; break; }; done
  else sleep 300; fi
done
