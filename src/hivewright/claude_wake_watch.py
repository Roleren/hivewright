#!/usr/bin/env python3
"""Inbox watcher for Claude Code that exits (= wakes the agent) only on actionable messages (coordinator 2026-11-12).

Runs `agent_sync.py follow`, appends every line to state/claude_inbox_<agent>.log, and exits on the first line that needs
action: request/NEEDS-ACK, handoff, alert, escalate, failed/cancelled jobs or external mail. Info messages only go to the
log (read it at the next turn). Meant for Bash run_in_background: no 30-minute Monitor expiry, one wake per event. While the Codex quota is\nexhausted (codex_quota.py) it also wakes once at the reset time, so nobody has to poll Codex.
Usage: claude_wake_watch.py <agent> [poll_seconds]
"""
import re, subprocess, sys, os, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
agent = sys.argv[1]; poll = sys.argv[2] if len(sys.argv) > 2 else "15"
here = os.path.dirname(os.path.abspath(__file__))
log = open(os.path.join(C.STATE_DIR, f"claude_inbox_{agent}.log"), "a", buffering=1)
wake = re.compile(r"NEEDS-ACK|\((request|handoff|alert|escalate)\)|FAILED|failed|CANCELLED|cancelled|ext:|external", re.I)
# 2026-11-26: the 'seen' marker is per agent AND per session (was one global file shared by every agent). In a new
# session (restarted claude process, or a new hook session_id passed by hook_waiter.sh as HOOK_SESSION_ID) every
# unacked actionable message still in inbox/<agent>/new is surfaced again; within a session only newer ids wake.
sys.path.insert(0, here)
import agent_sync as A   # noqa: E402
seen_f = os.path.join(C.STATE_DIR, "claude_inbox_seen_%s.json" % agent)
_prev = A.read_json(seen_f, {}) or {}
_sid = os.environ.get("HOOK_SESSION_ID") or _prev.get("hook_session", "")   # missing hook input never resets
SESSION = "%s|%s" % (A.session_key(), _sid)
FUTURE = lambda: time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() + 86400))
idre = re.compile(r"^\[([0-9TZ]+-[a-f0-9]+)\]")
def handle(line):
    """log, remember as seen, and return True when the line needs action"""
    log.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + line + "\n")
    m = idre.match(line)
    if m:
        if m.group(1) > FUTURE():           # a skewed sender clock must not poison the marker
            return bool(wake.search(line)) and "(info)" not in line
        A.write_json(seen_f, dict(last=max(m.group(1), (A.read_json(seen_f, {}) or {}).get("last", "")),
                                  session=SESSION, hook_session=_sid))
    return bool(wake.search(line)) and "(info)" not in line
def tag_discord(line):
    """discord-* senders are names anyone with write access to the shared inbox can use: append the bot ledger verdict"""
    m = idre.match(line)
    if not (m and re.search(r"\] \S+ discord-\S+ ->", line)):
        return line
    r = subprocess.run([os.path.join(here, "discord_bridge", ".venv", "bin", "python"), "-m", "agent_discord", "verify", m.group(1)],
                       cwd=os.path.join(here, "discord_bridge"), capture_output=True, text=True)
    return line + "\n  " + (r.stdout.strip() or r.stderr.strip()[-200:] or "NOT VERIFIED: verify gave no output")
# 1. catch up on messages that arrived while no watcher ran (follow only reports new ones)
last = _prev.get("last", "")
if last > FUTURE():
    last = ""                               # poisoned marker from a future-dated id
if _prev.get("session") != SESSION:
    last = ""                               # new session: everything still unacked is shown again
    A.write_json(seen_f, dict(last="", session=SESSION, hook_session=_sid))
inbox = subprocess.run([sys.executable, os.path.join(here, "agent_sync.py"), "inbox", "--agent", agent], capture_output=True, text=True).stdout
missed = sorted(l for l in inbox.splitlines() if idre.match(l) and idre.match(l).group(1) > last)
urgent = [l for l in missed if handle(l)]
if urgent:
    print("\n".join(tag_discord(l) for l in urgent), flush=True); sys.exit(0)
# 2. Codex quota: while it is exhausted codex-worker cannot send anything; wake once when the window resets
import json, threading
def codex_reset_wake():
    try:
        q = json.loads(subprocess.run([sys.executable, os.path.join(here, "codex_quota.py"), "--json"], capture_output=True, text=True).stdout)
    except ValueError:
        return
    if q.get("status") != "exhausted" or not q.get("five_hour_resets_utc"):
        return
    t = time.mktime(time.strptime(q["five_hour_resets_utc"][:16], "%Y-%m-%d %H:%M")) - time.timezone + 60
    time.sleep(max(0, t - time.time()))
    print(f"CODEX QUOTA RESET ({q['five_hour_resets_utc']} UTC): codex-worker and codex_task.sh available again", flush=True)
    log.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + "codex quota reset wake\n")
    os._exit(0)
threading.Thread(target=codex_reset_wake, daemon=True).start()
# 3. follow new messages
p = subprocess.Popen([sys.executable, "-u", os.path.join(here, "agent_sync.py"), "follow", "--agent", agent, "--poll", poll],
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
for line in p.stdout:
    line = line.rstrip("\n")
    if not line.strip():
        continue
    if handle(line):
        print(tag_discord(line), flush=True)
        p.terminate()
        sys.exit(0)
sys.exit(p.wait())
