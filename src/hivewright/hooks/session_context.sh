#!/bin/bash
# SessionStart hook v2 (token plan 2026-11-30): ROSTER + fresh HANDOFF brief (+ non-OK presence, usage line).
# Replaces session_context.sh (kept; revert = point settings.local.json back to it). Main session only (sub-agents never
# fire SessionStart). Regenerates HANDOFF.md (handoff.py, read-only sources, <1 s) so a compact/clear/resume always sees
# the current state, and resets the recall seen-set of this session (recall_hook.py) because the context was rebuilt.
# 2026-12-02 (timeout fix): the /clear of 07:40Z was CANCELLED by Claude Code after 10.05 s (transcript attachment
# hook_cancelled, timedOut) and a cancelled hook injects NOTHING. The old per-step caps (stdin 2 s + handoff 8 s +
# clear_path 8 s) could add up to > 18 s. Now: one wall-clock budget (BUDGET_MS, default 6000) shared by the optional
# steps, ROSTER + the last HANDOFF.md always printed, settings timeout raised to 30 s, and one run-log line per call in
# state/session_context2.log (utc, source, sid, rc, bytes, total ms, per-step ms/rc). Revert = .bak_20261202_timeout.
# 2026-12-02 (w68): + postclear_sweep.py step.
B="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"   # hivewright code dir (src/hivewright)
ST="$(python3 "$B/hw_config.py" state_dir)"; I="$(python3 "$B/hw_config.py" instance)"
LOG=$ST/session_context2.log
BUDGET_MS=${SC2_BUDGET_MS:-6000}
T0=$(date +%s%3N)
ms() { echo $(( $(date +%s%3N) - T0 )); }
left_s() { local l=$(( BUDGET_MS - $(ms) )); [ $l -lt 300 ] && l=300; printf '%d.%03d' $((l/1000)) $((l%1000)); }
input=$(timeout 1 cat 2>/dev/null)
read -r sid src < <(printf '%s' "$input" | python3 -c 'import json,sys,re
try: d=json.load(sys.stdin)
except Exception: d={}
print(re.sub(r"[^A-Za-z0-9_-]","",str(d.get("session_id","")))[:64] or "-", re.sub(r"[^a-z]","",str(d.get("source","")))[:16] or "-")' 2>/dev/null)
[ -n "$sid" ] && [ "$sid" != "-" ] && rm -f "$ST/recall_seen/$sid.json"
OUT=$(mktemp "$ST/.sc2_out.XXXXXX" 2>/dev/null) || OUT=$(mktemp)
steps="in=$(ms)"
{
cat "$I/prompts/ROSTER.md" 2>/dev/null
t=$(ms); timeout "$(left_s)" python3 "$B/handoff.py" >/dev/null 2>&1; r=$?; steps="$steps handoff=$(( $(ms)-t ))/$r"
[ $r -eq 124 ] && echo "(handoff.py hit the hook budget: brief below is the previous HANDOFF.md; run handoff.py for a fresh one)"
sed -n '/^## BRIEF$/,/^## DETAIL$/p' "$I/HANDOFF.md" 2>/dev/null | grep -v '^## ' | grep -v '^$'
S="$(python3 "$B/hw_config.py" mailbox)/AGENTS_STATUS.md"
bad=$(grep -E '^\| [a-z-]+ \|' "$S" 2>/dev/null | grep -v '^| agent' | awk -F'|' '{gsub(/ /,"",$2); gsub(/^ +| +$/,"",$3); if ($3 != "OK") printf "%s=%s; ", $2, $3}')
printf 'Live presence: %s\n' "${bad:-all OK}"
# urgency_enforcement_20261203: idle workers with fitting READY rows + aging (capacity.py brief; token-free, fail-open).
# Disable: CAPACITY_GUARD=off or touch state/capacity_guard.off; revert = session_context2.sh.bak_20261203_urgency
t=$(ms); timeout "$(left_s)" python3 "$B/capacity.py" brief 2>/dev/null; r=$?; steps="$steps cap=$(( $(ms)-t ))/$r"
# post-clear check (wake plan 2026-12-01): what still runs (do not relaunch), what handed back, the owner's last messages
t=$(ms); timeout "$(left_s)" python3 "$B/clear_path.py" post 2>/dev/null; r=$?; steps="$steps post=$(( $(ms)-t ))/$r"
[ $r -eq 124 ] && echo "(post-clear check hit the hook budget: run \`python3 $B/clear_path.py post\` yourself now)"
# process sweep (postclear_and_api_20261202, Owner w68 2026-12-02): token-free /proc scan; --apply stops only the AUTO waiter
# classes (never R / dev apps / runner jobs); findings land in this hook output. Disable: POSTCLEAR_SWEEP=off|dry.
sarg=(); [ -n "$sid" ] && [ "$sid" != "-" ] && sarg=(--session "$sid")
t=$(ms); timeout "$(left_s)" python3 "$B/postclear_sweep.py" --apply --no-wait --max-lines 10 "${sarg[@]}" 2>/dev/null; r=$?; steps="$steps sweep=$(( $(ms)-t ))/$r"
[ $r -eq 124 ] && echo "(process sweep hit the hook budget: run \`python3 $B/postclear_sweep.py\` yourself now)"
# after a compaction (safety net for the ~1M auto-compact): the CORE rules verbatim, since a summary may have dropped them
if [ "$src" = "compact" ]; then
  MEMF=${CLEAR_MEMORY:-$(python3 "$B/hw_config.py" memory_dir)/MEMORY.md}
  echo "CORE RULES (verbatim from MEMORY.md, re-injected after compaction):"
  sed -n '/^## CORE/,/^## Index/p' "$MEMF" 2>/dev/null | grep -v '^## ' | grep -v '^$'
fi
printf '%s\n' "$steps" > "$OUT.steps"
} | head -c 10000 | tee "$OUT"
bytes=$(wc -c < "$OUT" 2>/dev/null); st=$(cat "$OUT.steps" 2>/dev/null)
printf '%s source=%s sid=%s rc=0 bytes=%s total_ms=%s %s\n' "$(date -u +%FT%TZ)" "$src" "$sid" "${bytes:-?}" "$(ms)" "$st" >> "$LOG" 2>/dev/null
rm -f "$OUT" "$OUT.steps" 2>/dev/null
exit 0
