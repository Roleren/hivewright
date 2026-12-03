#!/usr/bin/env python3
"""wake_triage.py - inbox watcher with triage for Claude Code (token plan 2026-11-30, point 4; replaces
claude_wake_watch.py in hook_waiter2.sh; claude_wake_watch.py itself is unchanged and still works).

Exits (= wakes the model through the asyncRewake hook) only when needed, and with a capped text:
  IMMEDIATE  discord-* senders (verify verdict appended; a VERIFIED message carries its FULL text, never cut),
             NEEDS-ACK alerts (job FAILED/BLOCKED, ...; 20 s settle so a cascade arrives as one wake),
             presence alerts about coordinator itself, any NEEDS-ACK request, the Codex quota reset.
  AUTO-ACK   no wake, logged + acked (no reply is sent): kind info (ops-reflect reflections etc.), presence-supervisor
             "... listening again (... resolved)" (and the matching pending "not listening" alert), usage notices
             (subject 'Usage notice/update' with no NEEDS-ACK). Usage footers of every message go to
             state/usage_footers.tsv. Messages that need an ack are never auto-acked.
  HOLD       everything else that used to wake (job DONE handoffs, external peer mail, other alerts/requests):
             coalesced for up to COALESCE s (1800 = one digest per 30 min; was 600) after the first held message, then one wake with all of them; an
             IMMEDIATE message flushes the held ones with it. Held ids survive a restart (state/wake_triage_pending_*).
  IGNORE     lines the old watcher ignored (acks etc.): unchanged, they stay unread (stop_guard still sees them).
Every decision: state/wake_triage_<agent>.log (tsv: utc, decision, id, from | subject). tick.py summarises it.
Env: WAKE_TRIAGE_DRYRUN=1 (log only, never ack), WAKE_TRIAGE_COALESCE=1800, WAKE_TRIAGE_SETTLE=20, WAKE_TRIAGE_MAXCH=3000.
Usage: wake_triage.py <agent> [poll_seconds]
"""
import json, os, queue, re, subprocess, sys, threading, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

agent = sys.argv[1]; poll = sys.argv[2] if len(sys.argv) > 2 else "15"
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import agent_sync as A   # noqa: E402
import wake_rules as WR   # noqa: E402  (v3, wake plan 2026-12-01: decision rules, digest text; revert = restore wake_triage.py.bak_20261201_wake)

DRY = os.environ.get("WAKE_TRIAGE_DRYRUN") == "1"
COALESCE = float(os.environ.get("WAKE_TRIAGE_COALESCE", "1800"))   # 600 until 2026-12-01 (process review action 3)
SETTLE = float(os.environ.get("WAKE_TRIAGE_SETTLE", "20"))
HEARTBEAT = float(os.environ.get("WAKE_TRIAGE_HEARTBEAT", "3300"))   # s without any wake -> one state line (keeps the 1 h cache); 0 = off
ACK_DELIVERED = os.environ.get("WAKE_TRIAGE_ACK_DELIVERED", "1") == "1"   # digest mail is acked by code when delivered
T0 = time.time()
HB = [T0 + HEARTBEAT]
MAXCH = int(os.environ.get("WAKE_TRIAGE_MAXCH", "3000"))
ST = C.STATE_DIR
inbox_log = open(os.path.join(ST, f"claude_inbox_{agent}.log"), "a", buffering=1)
tlog = open(os.path.join(ST, f"wake_triage_{agent}.log"), "a", buffering=1)
PEND_F = os.path.join(ST, f"wake_triage_pending_{agent}.json")
DELIV_F = os.path.join(ST, f"wake_delivered_{agent}.json")     # urgent ids shown to the model (read by stop_guard.sh)
RULE = {}                                                       # message id -> (decision, rule, reason)
USAGE_F = os.path.join(ST, "usage_footers.tsv")
seen_f = os.path.join(ST, "claude_inbox_seen_%s.json" % agent)       # same marker as claude_wake_watch.py
WAKE_RE = re.compile(r"NEEDS-ACK|\((request|handoff|alert|escalate)\)|FAILED|failed|CANCELLED|cancelled|ext:|external", re.I)
idre = re.compile(r"^\[([0-9TZ]+-[a-f0-9]+)\]")
USAGE_RE = re.compile(r"^\s*-*\s*(usage \([^)]+\):.*)$", re.I | re.M)
_prev = A.read_json(seen_f, {}) or {}
_sid = os.environ.get("HOOK_SESSION_ID") or _prev.get("hook_session", "")
SESSION = "%s|%s" % (A.session_key(), _sid)
FUTURE = lambda: time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() + 86400))
utc = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def tl(decision, mid, m, extra=""):
    frm = (m or {}).get("from", "?"); subj = " ".join(str((m or {}).get("subject", "")).split())[:140]
    tlog.write(f"{utc()}\t{decision}\t{mid}\t{frm} | {subj}{(' | ' + extra) if extra else ''}\n")


def msg(mid):
    return A.read_json(os.path.join(A.box(agent, "new"), mid + ".json"), None)


def unread(mid):
    return os.path.exists(os.path.join(A.box(agent, "new"), mid + ".json"))


def mark(mid):
    if mid > FUTURE():
        return
    A.write_json(seen_f, dict(last=max(mid, (A.read_json(seen_f, {}) or {}).get("last", "")), session=SESSION,
                              hook_session=_sid))


def usage_footer(m):
    for u in USAGE_RE.findall(str(m.get("body", ""))[-600:]):
        try:
            with open(USAGE_F, "a") as f:
                f.write(f"{m.get('time','')}\t{m.get('from','')}\t{' '.join(u.split())[:200]}\n")
        except OSError:
            pass


def classify(line, m):
    """-> now | settle | autoack | hold | ignore"""
    if m is None:                                  # unreadable: behave like the old watcher
        return "settle" if (WAKE_RE.search(line) and "(info)" not in line) else "ignore"
    try:
        d, rule, why = WR.decide(m, jobs_now())
    except Exception as e:                           # a rule error must never lose a wake
        d, rule, why = WR.SETTLE, "ERR", "rule error %s" % type(e).__name__
    RULE[m.get("id", "")] = (d, rule, why)
    if d == WR.DIGEST and rule == "R9" and not (WAKE_RE.search(line) and "(info)" not in line):
        return "ignore"                              # as before: acks and other non-waking kinds stay unread
    return {WR.NOW: "now", WR.SETTLE: "settle", WR.DIGEST: "hold", WR.ACK: "autoack"}[d]


_jobs = {"t": 0, "j": {}}


def jobs_now():
    if time.time() - _jobs["t"] > 20:
        _jobs.update(t=time.time(), j=WR.load_jobs(ST))
    return _jobs["j"]


def owner_active(window=1800):
    """Owner typed at the terminal or on Discord in the last `window` s (hook touch file, or the Discord ledger of wakes)"""
    for f in (os.path.join(ST, "owner_terminal_last.ts"), os.path.join(ST, "owner_discord_last.ts")):
        try:
            if time.time() - os.path.getmtime(f) < window:
                return True
        except OSError:
            pass
    return False


def coalesce_s():
    """digest interval: 10 min while Owner is active, 60 min at night (22-06 UTC) and on weekends, else COALESCE"""
    if os.environ.get("WAKE_TRIAGE_FIXED") == "1":
        return COALESCE
    if owner_active():
        return min(COALESCE, 600)
    g = time.gmtime()
    if g.tm_hour >= 22 or g.tm_hour < 6 or g.tm_wday >= 5:
        return max(COALESCE, 3600)
    return COALESCE


def state_line():
    try:
        r = subprocess.run([sys.executable, os.path.join(here, "state_line.py")], capture_output=True, text=True, timeout=90)
        return [l for l in r.stdout.splitlines() if l.strip()][:2]
    except Exception:
        return []


def ack(mid, m, why):
    tl("AUTOACK" if not DRY else "WOULD-AUTOACK", mid, m, why)
    if DRY:
        return
    try:
        subprocess.run([sys.executable, os.path.join(here, "agent_sync.py"), "ack", "--agent", agent, mid],
                       capture_output=True, text=True, timeout=30)
    except Exception as e:
        tl("ACK-FAILED", mid, m, repr(e)[:100])


def verify(mid):
    try:
        return _verify(mid)
    except Exception as e:
        return f"NOT VERIFIED: verify failed ({type(e).__name__})"


def _verify(mid):
    r = subprocess.run([os.path.join(here, "discord_bridge", ".venv", "bin", "python"), "-m", "agent_discord", "verify", mid],
                       cwd=os.path.join(here, "discord_bridge"), capture_output=True, text=True, timeout=30)
    return r.stdout.strip() or r.stderr.strip()[-200:] or "NOT VERIFIED: verify gave no output"


def render(mid, m, line):
    """one message for the wake text; returns (text, exempt_from_cap)"""
    if m is None:
        return line[:300], False
    flag = " NEEDS-ACK" if m.get("needs_ack") else ""
    frm = str(m.get("from", ""))
    subj = re.sub(r"^\[SIGNED ([^,\]]+), verified\]\s*", r"[signed] ", str(m.get("subject", "")))
    head = f"[{mid}] {frm} ({m.get('kind')}{flag}): {subj}"
    body = str(m.get("body", "")).strip()
    if frm.startswith("discord-"):
        v = verify(mid)
        if v.startswith("VERIFIED"):
            try:
                open(os.path.join(ST, "owner_discord_last.ts"), "w").write(utc())
            except OSError:
                pass
            return head + "\n  " + v + "\n  FULL TEXT: " + body, True      # never cut a verified Owner message
        return head[:400] + "\n  " + v, False
    if frm == "agent-sync-jobs":
        if "FAILED" in subj or "BLOCKED" in subj:
            tail = [l for l in body.splitlines() if l.strip()][-2:]
            return head + ("\n  log: " + " / ".join(t[:150] for t in tail) if tail else ""), False
        return head, False
    body = USAGE_RE.sub("", body).strip()
    snippet = " ".join(body.split())[:300]
    if snippet and snippet[:60] not in subj:
        head += "\n  " + snippet + ("…" if len(body) > 300 else "")
    return head, False


auto_since = []


def wake(now_items, reason):
    """print the wake text (stdout, read by hook_waiter2.sh) and exit"""
    pend = load_pending()
    ids, seen_ids = [], set()
    for mid, line in now_items + [(k, v["line"]) for k, v in sorted(pend.items())]:
        if mid in seen_ids or (mid and not unread(mid) and not mid.startswith("codex")):
            continue
        seen_ids.add(mid); ids.append((mid, line))
    if not ids:
        save_pending({})
        return False
    parts, size, cut = [], 0, 0
    for mid, line in ids:
        if mid.startswith("codex"):
            parts.append(line); continue
        m = msg(mid)
        t, exempt = render(mid, m, line)
        if not exempt and size + len(t) > MAXCH:
            cut += 1; continue
        parts.append(t); size += 0 if exempt else len(t) + 1
        tl("WAKE", mid, m, reason)
    if cut:
        parts.append(f"(+{cut} more held message(s) not shown: agent_sync.py inbox --agent {agent})")
    if auto_since:
        parts.append(f"(handled in code without a wake: {len(auto_since)}: " + "; ".join(a[:50] for a in auto_since[-3:]) + ")")
    urgent = [mid for mid, _ in now_items if not mid.startswith("codex")]
    digest = [mid for mid, _ in ids if mid not in urgent and not mid.startswith("codex")]
    acked = []
    if ACK_DELIVERED and not DRY:
        for mid in digest:
            m = msg(mid)
            if m is not None and not m.get("needs_ack") and "NEEDS-ACK" not in str(m.get("subject", "")) \
                    and not str(m.get("from", "")).startswith("discord-"):
                acked.append(mid)
    sl = state_line()
    if sl:
        parts.append("STATE: " + sl[0]); parts += sl[1:]
    if acked:
        parts.append(f"({len(acked)} digest item(s) above are already acked by code; ack only items marked NEEDS-ACK.)")
    if not urgent:
        parts.append("If nothing above needs action, reply with one line and stop: no tick.py, no inbox, no ack calls.")
    jobs_only = all(mid.startswith("codex") or (msg(mid) or {}).get("from") in ("agent-sync-jobs", "presence-supervisor")
                    for mid, _ in ids)
    print(("#JOBS_ONLY\n" if jobs_only else "") + "\n".join(parts), flush=True)
    for mid in acked:
        ack(mid, msg(mid), "delivered")
    try:
        old = (A.read_json(DELIV_F, {}) or {}).get("ids", [])
        A.write_json(DELIV_F, dict(ids=(old + urgent + [m for m in digest if m not in acked])[-200:], updated=utc()))
    except Exception:
        pass
    save_pending({})
    for mid, _ in ids:
        if not mid.startswith("codex"):
            mark(mid)
    return True


def load_pending():
    p = A.read_json(PEND_F, {}) or {}
    return {k: v for k, v in (p.get("pending") or {}).items() if unread(k)} if isinstance(p, dict) else {}


def save_pending(p):
    A.write_json(PEND_F, dict(pending=p, updated=utc()))


def handle(line, now_items):
    """log + classify one inbox line; returns 'now', 'settle' or None"""
    inbox_log.write(utc() + " " + line + "\n")
    mm = idre.match(line)
    if not mm:
        return None
    mid = mm.group(1)
    m = msg(mid)
    if m is not None:
        usage_footer(m)
    c = classify(line, m)
    if c == "autoack":
        why = "info" if (m or {}).get("kind") == "info" else "presence-resolved" if (m or {}).get("from") == "presence-supervisor" else "usage"
        r = RULE.get(mid)
        if r and r[1] in ("R1", "R4", "R4b"):
            why = "%s %s" % (r[1], r[2])
        ack(mid, m, why)
        if r and r[1] == "R4":                      # 'progressing again' withdraws the watch's own pending OVERDUE notice
            pend = load_pending()
            for k in WR.pair_closes(m, [dict(msg(k) or {}, id=k) for k in pend]):
                ack(k, msg(k), "withdrawn-by " + mid); pend.pop(k, None)
            save_pending(pend)
        auto_since.append(" ".join(str((m or {}).get("subject", "")).split()))
        if why == "presence-resolved":            # drop the pending 'X is not listening' alert it resolves
            who = str(m.get("subject", "")).split()[0]
            pend = load_pending()
            for k in list(pend):
                pm = msg(k) or {}
                if pm.get("from") == "presence-supervisor" and str(pm.get("subject", "")).startswith(who + " is not listening"):
                    ack(k, pm, "resolved-by " + mid); pend.pop(k)
            save_pending(pend)
        mark(mid)
        return None
    if c == "hold":
        pend = load_pending()
        pend.setdefault(mid, dict(t=time.time(), line=line[:400]))
        save_pending(pend)
        tl("HOLD", mid, m)
        mark(mid)
        return None
    if c in ("now", "settle"):
        now_items.append((mid, line))
        tl("IMMEDIATE" if c == "now" else "SETTLE", mid, m)
        return c
    mark(mid)
    return None


def main():
    # 1. catch up (same rules as claude_wake_watch.py: new session -> every unacked message again)
    last = _prev.get("last", "")
    if last > FUTURE():
        last = ""
    if _prev.get("session") != SESSION:
        last = ""
        A.write_json(seen_f, dict(last="", session=SESSION, hook_session=_sid))
    inbox = subprocess.run([sys.executable, os.path.join(here, "agent_sync.py"), "inbox", "--agent", agent],
                           capture_output=True, text=True).stdout
    pend0 = load_pending()
    missed = sorted(l for l in inbox.splitlines() if idre.match(l) and idre.match(l).group(1) > last
                    and idre.match(l).group(1) not in pend0)
    now_items, mode = [], None
    for l in missed:
        c = handle(l, now_items)
        mode = "now" if (c == "now" or mode == "now") else (c or mode)
    if mode == "now" and wake(now_items, "catch-up immediate"):
        sys.exit(0)
    settle_at = time.time() + SETTLE if mode == "settle" else None

    q = queue.Queue()

    # 2. Codex quota reset wake (as in claude_wake_watch.py)
    def codex_reset_wake():
        try:
            qq = json.loads(subprocess.run([sys.executable, os.path.join(here, "codex_quota.py"), "--json"],
                                           capture_output=True, text=True).stdout)
        except ValueError:
            return
        if qq.get("status") != "exhausted" or not qq.get("five_hour_resets_utc"):
            return
        t = time.mktime(time.strptime(qq["five_hour_resets_utc"][:16], "%Y-%m-%d %H:%M")) - time.timezone + 60
        time.sleep(max(0, t - time.time()))
        q.put(("codex", f"CODEX QUOTA RESET ({qq['five_hour_resets_utc']} UTC): codex-worker and codex_task.sh available again"))
    threading.Thread(target=codex_reset_wake, daemon=True).start()

    # 3. follow new messages
    p = subprocess.Popen([sys.executable, "-u", os.path.join(here, "agent_sync.py"), "follow", "--agent", agent, "--poll", poll],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def reader():
        for line in p.stdout:
            q.put(("line", line.rstrip("\n")))
        q.put(("eof", ""))
    threading.Thread(target=reader, daemon=True).start()

    while True:
        pend = load_pending()
        dl = [v["t"] + coalesce_s() for v in pend.values()] + ([settle_at] if settle_at else [])
        if HEARTBEAT > 0:
            dl.append(HB[0])
        timeout = min(60, max(0.5, min(dl) - time.time())) if dl else 60
        try:
            kind, line = q.get(timeout=timeout)
        except queue.Empty:
            kind, line = "tick", ""
        if kind == "codex":
            inbox_log.write(utc() + " codex quota reset wake\n")
            now_items.append(("codex-reset", line))
            if wake(now_items, "codex reset"):
                p.terminate(); sys.exit(0)
            continue
        if kind == "eof":
            if now_items or load_pending():
                wake(now_items, "follow ended")
            sys.exit(p.wait())
        if kind == "line" and line.strip():
            c = handle(line, now_items)
            if c == "now":
                if wake(now_items, "immediate"):
                    p.terminate(); sys.exit(0)
                now_items = []
            elif c == "settle" and not settle_at:
                settle_at = time.time() + SETTLE
        t = time.time()
        if settle_at and t >= settle_at:
            settle_at = None
            if wake(now_items, "settled"):
                p.terminate(); sys.exit(0)
            now_items = []
        pend = load_pending()
        if pend and t >= min(v["t"] for v in pend.values()) + coalesce_s():
            if wake(now_items, "coalesced %ds" % coalesce_s()):
                p.terminate(); sys.exit(0)
            now_items = []
        if HEARTBEAT > 0 and t >= HB[0] and not pend and not now_items and not settle_at:
            g = time.gmtime()
            if (g.tm_hour >= 22 or g.tm_hour < 6) and not owner_active(7200) and os.environ.get("WAKE_TRIAGE_NO_NIGHT") != "1":
                HB[0] = t + 1800                     # night: no heartbeat (one cache rewrite in the morning); look again in 30 min
                continue
            tl("HEARTBEAT", "-", {}, "%d s without a wake" % HEARTBEAT)
            sl = state_line()
            print("#JOBS_ONLY\nHEARTBEAT (no mail; keeps the prompt cache warm).\n" + "\n".join(["STATE: " + sl[0]] + sl[1:] if sl else [])
                  + "\nIf nothing above needs action, reply with one line and stop: no tick.py, no inbox, no ack calls.", flush=True)
            p.terminate(); sys.exit(0)


if __name__ == "__main__":
    main()
