#!/usr/bin/env python3
"""Presence supervisor (coordinator 2026-11-17): alert when mail waits for an agent whose inbox watcher is not armed.

Token-free: a plain Python loop, run as an agent_sync job. It never polls an LLM; agents are only woken by real mail (their
own watchers) or by an alert from here. Signals (written by the watchers themselves, see agent_sync.py presence/receipts):
  external agents  presence/<agent>.json (armed + heartbeat every 60 s, or "fired")  and  receipts/<agent>/<msg>.json
  internal agents  state/agents/<agent>.json heartbeat (updated every 60 s by `follow`, which claude_wake_watch.py runs)
Problem = an actionable message older than GRACE without receipt (external) or unacked (internal) while the recipient's
watcher has no heartbeat for > STALE. Alerts: first to coordinator (agent_sync alert -> wakes it), then after ESCALATE to
Owner on Discord; at once to Discord if coordinator itself is deaf. One alert per episode; "resolved" when it clears.
Writes agent_mail/AGENTS_STATUS.md (on change). Usage: presence_supervisor.py [--loop 60] [--once] [--dry-run]

Night-noise fix (2026-12-02, after 3 Discord pages between 03:15 and 05:24 Oslo that were all routine JOB DONE notices):
  * coordinator urgency follows wake_triage's own rules (wake_rules.decide): NOW/SETTLE mail unread > STUCK while the
    waiter is armed is a real wake failure; DIGEST mail (routine JOB DONE etc.) is held by design for up to 60 min at
    night, so it only counts after DIGEST_MAX; code-acked kinds never count; this supervisor's own alerts never count.
  * STUCK (armed) -> self-heal first: one NOW-class inbox alert re-wakes the session; Discord only if still stuck after
    ESCALATE. DEAF (no follow heartbeat; nothing here can re-arm a Claude hook) -> Discord once the heartbeat is stale
    > DEAF_PAGE. A pending Discord message from Owner himself pages at once (he is awake and waiting).
  * Quiet hours (Oslo 22-08 and weekends): no Discord except Owner-waiting, zombies > ZOMBIE_DISCORD; deferred pages are
    re-evaluated each minute and go out at 08:00 if the problem still exists. Usage notices go to the inbox instead.
  * Unread-mail alert: routine notices (JOB ... DONE, info) do not count; Claude sub-agents (internal tool=claude, not
    coordinator) are reported to coordinator's inbox (digest), never to Discord: Owner cannot wake them.
  * At most one Discord page per agent per PAGE_EVERY (except Owner-waiting). Every decision is printed to the job log.
"""
import argparse, datetime as dt, json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import agent_sync as A   # noqa: E402
try:
    import wake_rules as WR   # noqa: E402  (the triage rules of wake_triage.py: same urgency as the waiter)
except Exception:             # pragma: no cover
    WR = None

EXTERNAL_AGENTS = tuple(C.get("presence", "external_agents", [C.REMOTE_WORKER]))
INTERNAL_AGENTS = (C.COORDINATOR,)
STATUS_ONLY = tuple(C.get("presence", "status_only", []))   # peers on other machines: shown in the status page, never alerted
# containers that see only the mailbox mount run this copy of the tool; refreshed whenever the original changes
TOOL_COPY = os.path.join(A.EXTERNAL, "tool", "agent_sync.py")


def sync_tool_copy():
    """Refresh the mailbox copy of the tool (agent_sync.py + hw_config.py) for containers that see only the mailbox."""
    for name in ("agent_sync.py", "hw_config.py"):
        src, dst = os.path.join(here, name), os.path.join(os.path.dirname(TOOL_COPY), name)
        if not os.path.exists(dst) or os.path.getmtime(src) > os.path.getmtime(dst):
            tmp = dst + ".tmp"
            with open(src) as f, open(tmp, "w") as g:
                g.write(f.read())
            os.chmod(tmp, 0o644); os.replace(tmp, dst)
CUTOFF = "2026-11-17T18:30:00+00:00"     # messages before receipts existed are never "unread"
GRACE, STALE, ESCALATE = 600, 180, 1800
REARM = 120  # a fired one-shot watcher must be re-armed within 2 min, else the agent counts as unarmed
WAKE_KINDS = ("request", "handoff", "alert", "escalate", "external")
STATE_F = os.path.join(A.HOME, "presence_supervisor.json")
STUCK = 15 * 60   # seconds an unread URGENT (NOW/SETTLE) message may wait while armed before the self-heal re-wake
DIGEST_MAX = 3600 + 900   # longest wake_triage digest window (60 min at night) + 15 min: a held item older is lost
DEAF_PAGE = 45 * 60       # follow heartbeat stale this long (mail waiting) before Owner is paged; long turns are shorter
PAGE_EVERY = 3 * 3600     # at most one Discord page per agent per 3 h (Owner-waiting exempt)
QUIET_FROM, QUIET_TO = 22, 8   # Oslo hours; weekends are quiet all day


def log(text):
    print("%s %s" % (A.now(), text), flush=True)


def oslo(t=None):
    t = time.time() if t is None else t
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromtimestamp(t, ZoneInfo(C.TIMEZONE))
    except Exception:
        return dt.datetime.fromtimestamp(t, dt.timezone(dt.timedelta(hours=1)))


def quiet_now(t=None):
    """the owner's quiet hours: Oslo 22:00-08:00 and the whole weekend"""
    d = oslo(t)
    return d.weekday() >= 5 or d.hour >= QUIET_FROM or d.hour < QUIET_TO


_JOBS = {"t": 0, "j": {}}


def jobs_now():
    if WR is not None and time.time() - _JOBS["t"] > 60:
        try:
            _JOBS.update(t=time.time(), j=WR.load_jobs(C.STATE_DIR))
        except Exception:
            pass
    return _JOBS["j"]


def urgency(m, jobs=None):
    """'urgent' (wake_triage wakes at once / after 20 s), 'digest' (held up to 60 min), 'none' (acked by code)"""
    if WR is None:
        return "urgent"
    try:
        d = WR.decide(m, jobs_now() if jobs is None else jobs)[0]
    except Exception:
        return "urgent"
    return {WR.NOW: "urgent", WR.SETTLE: "urgent", WR.DIGEST: "digest", WR.ACK: "none"}.get(d, "urgent")


def own_alert(agent, m):
    """this supervisor's alert about the agent itself (self-heal message): never counts as mail it fails to read"""
    return m.get("from") == "presence-supervisor" and str(m.get("subject", "")).startswith(agent + " ")


def owner_waiting(pending):
    return any(str(m.get("from", "")).startswith("discord-") for m in pending)


def internal_problem(pending, hb_age):
    """coordinator: -> (None|'stuck'|'deaf', reason). pending: unread wake mail (> GRACE) with '_urg' set."""
    if not pending:
        return None, ""
    if hb_age >= STALE:
        return "deaf", "no follow heartbeat for %d min" % (hb_age // 60)
    late = [m for m in pending if (m.get("_urg") == "urgent" and age(m.get("time")) > STUCK)
            or (m.get("_urg") == "digest" and age(m.get("time")) > DIGEST_MAX)]
    if late:
        return "stuck", "STUCK: armed but %d message(s) unread past their wake time (urgent > %d min / digest > %d min)" % (
            len(late), STUCK // 60, DIGEST_MAX // 60)
    return None, ""


def page_ok(st, agent, now_t=None, waiting=False):
    """may Owner be paged on Discord about this agent now? -> (bool, why not)"""
    if waiting:
        return True, ""
    if quiet_now(now_t):
        return False, "quiet hours (Oslo 22-08 / weekend)"
    last = (st.get("last_page") or {}).get(agent, 0)
    if (now_t or time.time()) - last < PAGE_EVERY:
        return False, "paged about %s < %d h ago" % (agent, PAGE_EVERY // 3600)
    return True, ""


def age(iso):
    return A.age_s(iso) if iso else 1e9


def check_external(agent):
    d = os.path.join(A.EXTERNAL, "to_external", agent)
    rd = os.path.join(A.EXTERNAL, "receipts", agent)
    p = A.read_json(os.path.join(A.EXTERNAL, "presence", agent + ".json"), {}) or {}
    # a watcher armed after a message arrived has shown it (--new), even if an older tool version wrote no receipt
    armed_since = p.get("armed_since", "")
    pending = []
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not fn.endswith(".json") or os.path.exists(os.path.join(rd, fn)):
            continue
        m = A.read_json(os.path.join(d, fn), {})
        if m.get("time", "") >= CUTOFF and age(m.get("time")) > GRACE and m.get("time", "") > armed_since:
            pending.append(m)
    # armed and alive, or woke its agent less than GRACE ago (time to work and re-arm)
    armed = (p.get("watcher") == "armed" and age(p.get("heartbeat")) < STALE) or \
            (p.get("watcher") == "fired" and age(p.get("fired")) < REARM)
    hb = p.get("heartbeat") or "never"
    return pending, armed, "watcher %s, last heartbeat %s" % (p.get("watcher", "no presence file"), hb)


def check_internal(agent):
    pending = []
    for mid in sorted(A.unread_ids(agent)):
        m = A.read_json(os.path.join(A.box(agent, "new"), mid + ".json"), {}) or {}
        if m.get("kind") in WAKE_KINDS and m.get("time", "") >= CUTOFF and age(m.get("time")) > GRACE \
                and not own_alert(agent, m):
            u = urgency(m)
            if u != "none":
                m["_urg"] = u
                pending.append(m)
    rec = A.read_json(A.agent_path(agent), {}) or {}
    armed = age(rec.get("heartbeat")) < STALE
    return pending, armed, "follow heartbeat %s" % rec.get("heartbeat", "never")


# ---- unread-mail Discord alert (Owner 2026-11-26, after remote-claude missed two requests for 3.5 h) ----
# An agent (internal or external, not coordinator: STUCK covers it) with mail unacked/unread > UNREAD_A that was
# restarted after the mail arrived or whose usage window reset since (optional 'usage_resets_utc' in its presence or agent
# record), or unacked > UNREAD_B while its heartbeat is alive -> ONE Discord line to Owner, at most once per agent per
# UNREAD_EVERY; on weekends (Oslo) only when the oldest waits > UNREAD_WEEKEND. Agents without a heartbeat for a day are
# dormant and skipped. External "unread" = no receipt, or delivered only to an earlier session (lost in a restart).
UNREAD_A, UNREAD_B, UNREAD_EVERY, UNREAD_WEEKEND, DORMANT = 1800, 3600, 3 * 3600, 6 * 3600, 86400
SKIP_UNREAD = (C.COORDINATOR, "presence-supervisor", "agent-sync-jobs")


def routine(m):
    """owner notices that need nobody's attention now: JOB ... DONE handoffs, info"""
    if m.get("needs_ack") or "NEEDS-ACK" in str(m.get("subject", "")):
        return False
    if m.get("kind") == "info":
        return True
    return m.get("from") == "agent-sync-jobs" and bool(re.match(r"JOB \S+ DONE\b", str(m.get("subject", ""))))


def claude_subagent(agent):
    """internal Claude agents other than coordinator are its sub-agents (rc-p3-lead ...): Owner cannot wake them"""
    if agent in EXTERNAL_AGENTS or agent == C.COORDINATOR:
        return False
    rec = A.read_json(A.agent_path(agent), {}) or {}
    return rec.get("tool") == "claude"


def unread_external(agent):
    d = os.path.join(A.EXTERNAL, "to_external", agent)
    p = A.read_json(os.path.join(A.EXTERNAL, "presence", agent + ".json"), {}) or {}
    out = []
    for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not fn.endswith(".json"):
            continue
        m = A.read_json(os.path.join(d, fn), {}) or {}
        if m.get("time", "") < CUTOFF or age(m.get("time")) > A.RESHOW_S + 6 * 3600:
            continue
        r = A.receipt_state(agent, fn[:-5])
        lost = r.get("state") == "delivered" and r.get("session") and p.get("session") and r["session"] != p["session"]
        if not r or lost:
            out.append(m)
    return out, p.get("heartbeat"), p.get("session_since"), p.get("usage_resets_utc")


def unread_internal(agent):
    out = []
    for mid in sorted(A.unread_ids(agent)):
        m = A.read_json(os.path.join(A.box(agent, "new"), mid + ".json"), {}) or {}
        if m.get("kind") in WAKE_KINDS and m.get("time", "") >= CUTOFF:
            out.append(m)
    rec = A.read_json(A.agent_path(agent), {}) or {}
    return out, rec.get("heartbeat"), rec.get("session_since"), rec.get("usage_resets_utc")


def weekend_now():
    return oslo().weekday() >= 5


def check_unread(st, dry):
    sent = st.setdefault("unread_alert", {})
    internal = [x for x in A.agents() if x not in SKIP_UNREAD and not x.startswith("discord-")]
    lines = []
    for agent, fn in [(a, unread_external) for a in EXTERNAL_AGENTS] + [(a, unread_internal) for a in internal]:
        msgs, hb, restarted, resets = fn(agent)
        msgs = [m for m in msgs if not routine(m)]
        if not msgs or age(hb) > DORMANT:
            continue
        old = age(msgs[0].get("time"))
        t0 = msgs[0].get("time", "")
        alive = age(hb) < STALE
        r_iso = (resets or "").replace("Z", "+00:00")
        reset_passed = bool(r_iso) and r_iso > t0 and 0 <= A.age_s(r_iso) < 1e8
        cond = (old > UNREAD_A and ((restarted or "") > t0 or reset_passed)) or (old > UNREAD_B and alive)
        if not cond or time.time() - sent.get(agent, 0) < UNREAD_EVERY:
            continue
        hhmm = t0[11:16]
        if claude_subagent(agent):       # its parent session is coordinator: tell it (digest), not Owner
            text = "[sub-agent] %s: %d unread since %s UTC (%s), not picking up - check it or close it" % (
                agent, len(msgs), hhmm, str(msgs[0].get("subject", ""))[:60])
            notify(text, False, dry)
        else:
            d = oslo()
            night = d.hour >= QUIET_FROM or d.hour < QUIET_TO
            if night or (weekend_now() and old < UNREAD_WEEKEND):
                continue                 # re-evaluated every minute: goes out at 08:00 Oslo if still unread
            text = "%s: %d unread since %s UTC, not picking up - please wake it" % (agent, len(msgs), hhmm)
            notify(text, True, dry)
        log("unread-alert " + text)
        if not dry:
            sent[agent] = time.time()
        lines.append(text)
    return lines


def notify(text, discord, dry):
    if dry:
        print(("DISCORD " if discord else "ALERT ") + text); return
    if discord:
        subprocess.run([os.path.join(here, "discord_say.sh"), text], capture_output=True)
    else:
        subprocess.run([sys.executable, os.path.join(here, "agent_sync.py"), "send", "--from", "presence-supervisor",
                        "--to", C.COORDINATOR, "--kind", "alert", "--subject", text[:280], "--body", text], capture_output=True)


ZOMBIE_ALERT, ZOMBIE_DISCORD = 200, 1000   # 2026-11-17: thousands of zombies hit the container's process limit
USAGE_SCRIPT = C.USAGE_SCRIPT   # optional usage reporter (prints JSON); empty = skip
USAGE_EVERY, USAGE_LEVELS = 300, (90, 98)


def check_usage(st, dry):
    """coordinator's own Claude limits (Owner 2026-11-17): Discord at >= 90% and >= 98% of the 5-hour or weekly window.
    A session that hit the limit does not resume by itself after the reset (2026-11-17: out 21:10-06:44), so also tell
    Owner when a window has reset while coordinator's watcher is still down. Reads usage only; costs no tokens."""
    u = st.setdefault("usage", {})
    if time.time() - u.get("checked", 0) < USAGE_EVERY:
        return u.get("line", "")
    u["checked"] = time.time()
    try:
        r = json.loads(subprocess.run([sys.executable, USAGE_SCRIPT, "--json"], capture_output=True, text=True, timeout=60).stdout)
    except (ValueError, subprocess.TimeoutExpired, OSError):
        return u.get("line", "usage: unreadable")
    parts = []
    for key, name in (("five_hour", "5h"), ("seven_day", "week")):
        w = r.get(key) or {}
        pct, resets = float(w.get("utilization") or 0), str(w.get("resets_at") or "")[:16].replace("T", " ")
        parts.append("%s %d%% (resets %s UTC)" % (name, pct, resets))
        level = sum(pct >= x for x in USAGE_LEVELS)
        prev = u.get(key, 0)
        if level > prev:
            q = quiet_now()
            notify(("[quiet hours, not sent to Discord] " if q else "") +
                   "coordinator usage %s at %d%% (resets %s UTC): plan delegation to remote-claude/Codex%s." % (
                name, pct, resets, "; it will stop at 100% and not resume by itself" if level == 2 else ""), not q, dry)
        if prev == 2 and level == 0:
            u[key + "_reset_pending"] = A.now()      # window reset after reaching >= 98%: check that the agent came back
        u[key] = level
        since = u.get(key + "_reset_pending")
        if since:
            rec = A.read_json(A.agent_path(C.COORDINATOR), {}) or {}
            if age(rec.get("heartbeat")) < STALE:
                u.pop(key + "_reset_pending")       # its watcher is armed again
            elif age(since) > 600 and not quiet_now():   # at night: wait for 08:00 Oslo (Owner asleep)
                notify("coordinator's %s limit reset at %s, but its session is still idle (watcher heartbeat %s). "
                       "Type 'continue' in its terminal." % (name, since, rec.get("heartbeat", "never")), True, dry)
                u.pop(key + "_reset_pending")
    u["line"] = "coordinator usage: " + ", ".join(parts)
    return u["line"]


def check_zombies(st, dry):
    """Count zombie processes per parent (this container); alert me above ZOMBIE_ALERT, Owner above ZOMBIE_DISCORD."""
    by_parent = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if fields[0] == "Z":
            by_parent[fields[1]] = by_parent.get(fields[1], 0) + 1
    total = sum(by_parent.values())
    top = sorted(by_parent.items(), key=lambda x: -x[1])[:3]
    desc = ", ".join("%d under pid %s (%s)" % (n, pp, _cmd(pp)) for pp, n in top)
    level = 2 if total > ZOMBIE_DISCORD else 1 if total > ZOMBIE_ALERT else 0
    if level > st.get("zombie_level", 0):
        notify("%d zombie processes on %s: %s. Parent does not reap its children."
               % (total, A.socket.gethostname(), desc), level == 2, dry)
    st["zombie_level"] = level
    return "Zombie processes: %d%s" % (total, (" (" + desc + ")") if total else "")


def _cmd(pid):
    try:
        with open("/proc/%s/cmdline" % pid) as f:
            return f.read().replace("\0", " ")[:80].strip()
    except OSError:
        return "?"


def step(dry=False):
    sync_tool_copy()
    st = A.read_json(STATE_F, {}) or {}
    rows = []
    for agent, fn in [(a, check_external) for a in EXTERNAL_AGENTS] + [(a, check_internal) for a in INTERNAL_AGENTS]:
        pending, armed, info = fn(agent)
        ep = st.get(agent)
        if agent in INTERNAL_AGENTS:
            rec = A.read_json(A.agent_path(agent), {}) or {}
            kind, why = internal_problem(pending, age(rec.get("heartbeat")))
            problem = kind is not None
            if why:
                info = "%s; %s" % (why, info)
        else:
            kind, problem = "deaf", bool(pending) and not armed
        if agent in STATUS_ONLY:
            rows.append("| %s | %s | %s | %d |" % (agent, "OK" if not problem else "not listening (status only)", info, len(pending)))
            continue
        if problem:
            oldest = pending[0]
            msg = "%s is not listening: %d message(s) waiting, oldest %s (%s, %d min); %s" % (
                agent, len(pending), oldest.get("id"), str(oldest.get("subject", ""))[:80], age(oldest.get("time")) // 60, info)
            if not ep:
                ep = st[agent] = dict(since=A.now(), discord=False, kind=kind)
                log("episode start %s" % msg)
                if agent not in INTERNAL_AGENTS:
                    notify(msg, False, dry)          # external: coordinator first (wakes it)
                elif kind == "stuck":
                    notify(msg, False, dry)          # self-heal: a NOW-class inbox alert re-wakes the armed session
            ep["kind"] = kind
            waiting = agent in INTERNAL_AGENTS and owner_waiting(pending)
            if agent in INTERNAL_AGENTS:
                due = waiting or (kind == "stuck" and age(ep["since"]) > ESCALATE) or \
                      (kind == "deaf" and age(rec.get("heartbeat")) > DEAF_PAGE)
            else:
                due = age(ep["since"]) > ESCALATE
            if due and not ep.get("discord"):
                ok, whynot = page_ok(st, agent, waiting=waiting)
                if ok:
                    notify(msg + (" - the owner's Discord message is waiting" if waiting else
                                  " - escalated after %d min" % (age(ep["since"]) // 60)), True, dry)
                    ep["discord"] = True
                    st.setdefault("last_page", {})[agent] = time.time()
                    log("PAGED " + msg)
                elif ep.get("deferred") != whynot:
                    ep["deferred"] = whynot
                    log("page deferred (%s): %s" % (whynot, msg))
        elif ep:
            log("episode end %s (since %s, discord=%s)" % (agent, ep["since"], ep.get("discord")))
            if ep.get("discord") or agent not in INTERNAL_AGENTS:   # external: withdraws the inbox alert (auto-acked)
                notify("%s is listening again (problem since %s resolved)" % (agent, ep["since"]), ep.get("discord"), dry)
            del st[agent]
        rows.append("| %s | %s | %s | %d |" % (agent, "OK" if not problem else "NOT LISTENING", info, len(pending)))
    check_unread(st, dry)
    zline = check_zombies(st, dry) + "\n\n" + check_usage(st, dry)
    A.write_json(STATE_F, st)
    report = "# Agent presence (presence_supervisor.py)\n\n| agent | state | watcher | waiting > %d min |\n|---|---|---|---|\n%s\n\n%s\n" % (
        GRACE // 60, "\n".join(rows), zline)
    out = os.path.join(A.EXTERNAL, "AGENTS_STATUS.md")
    with open(out + ".tmp", "w") as f:
        f.write("Updated %s\n%s" % (A.now(), report))
    os.replace(out + ".tmp", out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(); p.add_argument("--loop", type=float, default=60); p.add_argument("--once", action="store_true")
    p.add_argument("--dry-run", action="store_true"); a = p.parse_args()
    while True:
        step(a.dry_run)
        if a.once:
            break
        time.sleep(a.loop)
