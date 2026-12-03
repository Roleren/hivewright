#!/usr/bin/env python3
"""waiter_lint.py - PreToolUse hook (matcher "Bash"), INSTALLED 2026-12-02 (Owner w68: "block") in
the project .claude/settings.local.json.
Stops the two waiter bugs that left 22 hung shells on 2026-12-02 BEFORE they start, in the main session and in every
sub-agent (project hooks fire for sub-agent tool calls too):
  R1 self-matching pgrep:  `until ! pgrep -f "X"` / `while pgrep -f "X"` - the waiting bash has X in its own command line,
     so pgrep always finds it. Fix: pgrep -f "[X]first-char-bracketed", or better wait on a done file / job state.
  R2 unbounded wait:       until/while loop that sleeps with no time limit (no `timeout`, deadline, SECONDS, counter).
Output: deny with a reason that contains the fix (Claude rewrites the command), or nothing. Never blocks anything else.
Env WAITER_LINT=deny (default) | warn (reason goes to stderr only, the command runs) | off.
Test: echo '{"tool_name":"Bash","tool_input":{"command":"until ! pgrep -f \\"foo\\"; do sleep 5; done"}}' | waiter_lint.py
"""
import json, os, re, sys

LOOP = re.compile(r"\b(until|while)\b[^;]*;\s*do\b", re.S)
SELF = re.compile(r"(until\s+!\s*|while\s+)pgrep\s+(?:-\w+\s+)*-\w*f\w*\s+(?:-\w+\s+)*([\"']?)([^\"'\s]+)\2")
BOUND = re.compile(r"\btimeout\s+\d|deadline|SECONDS|\$\(\(\s*\w+\s*[+-]|\bi\s*-l[te]\b|-lt\s+\d|-gt\s+\$|date\s+\+%s.*-g[te]|max_?wait|tries|attempt", re.I)
SLEEPY = re.compile(r"\bsleep\b")


def check(cmd):
    if not LOOP.search(cmd):
        return None
    m = SELF.search(cmd)
    if m and not m.group(3).startswith("["):
        pat = m.group(3)
        fixed = f"[{pat[0]}]{pat[1:]}" if pat else pat
        return (f"waiter_lint R1: `pgrep -f \"{pat}\"` inside an until/while loop matches this shell's own command line, "
                f"so the loop never ends (22 hung waiters on 2026-12-02). Use pgrep -f \"{fixed}\", or better wait for a done "
                "file / `agent_sync.py job show <id>` state, always with a time limit (timeout N bash -c '...' or a deadline).")
    if SLEEPY.search(cmd) and not BOUND.search(cmd):
        return ("waiter_lint R2: this until/while loop sleeps with no time limit. Add one (e.g. `timeout 7200 bash -c '...'` "
                "or `deadline=$(( $(date +%s) + 7200 ))` checked in the loop) and report what happened when it expires; "
                "prefer a done-marker file or a real pid (kill -0 PID) over pattern matching.")
    return None


def main():
    mode = os.environ.get("WAITER_LINT", "deny")
    if mode == "off":
        return 0
    try:
        d = json.load(sys.stdin)
    except Exception:
        return 0
    if d.get("tool_name") != "Bash":
        return 0
    why = check(str((d.get("tool_input") or {}).get("command", "")))
    if not why:
        return 0
    if mode == "warn":
        print(why, file=sys.stderr); return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": why}}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
