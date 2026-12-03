#!/usr/bin/env python3
"""wake_rules.py - PROTOTYPE (wake efficiency plan 2026-12-01). NOT live: nothing imports it.

Pure decision functions for inbox events of coordinator, meant to replace `classify()` in
agent_sync/wake_triage.py and the unread test in agent_sync/stop_guard.sh once Owner approves.
No I/O except `load_jobs()`; every rule returns (decision, rule id, reason) so the triage log explains itself.

Decisions
  NOW      wake the model at once (Owner on Discord, alerts about the session itself)
  SETTLE   wake after a 20 s settle window (failures, NEEDS-ACK requests): unchanged from wake_triage.py
  DIGEST   hold for the next digest (<= 30 min); code acks at delivery, the model only reads one line
  ACK      code acks silently, one line in the digest footer ("handled in code: N")
Safety rule: anything the rules do not recognise is DIGEST or SETTLE, never ACK. A message with needs_ack is never ACKed
by code, except the two pair rules R3/R4 that only close an alert the *sender itself* has withdrawn.
"""
import glob, json, os, re
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

NOW, SETTLE, DIGEST, ACK = "NOW", "SETTLE", "DIGEST", "ACK"
ME = C.COORDINATOR
JOB_RE = re.compile(r"^JOB (\S+) (DONE|FAILED|BLOCKED|CANCELLED)\b")
WATCH_BAD = re.compile(r"^WATCH (\S+) (OVERDUE|STALLED|MISSING)\b")
WATCH_OK = re.compile(r"^WATCH (\S+) (progressing again|recovered|closed)\b")
LIVE = ("queued", "running", "done", "waiting")          # successor states that need nobody


def load_jobs(state_dir):
    jobs = {}
    for f in glob.glob(os.path.join(state_dir, "jobs", "*.json")):
        try:
            j = json.load(open(f)); jobs[j["id"]] = j
        except Exception:
            continue
    return jobs


def successors(jobs, jid, at=None):
    """jobs that name jid in --after (created before `at`, an ISO time, when given)"""
    return [j for j in jobs.values() if jid in (j.get("after") or []) and (at is None or str(j.get("created", "")) <= at)]


def exit_code(j):
    h = (j or {}).get("history") or []
    return h[-1].get("code") if h else (j or {}).get("exit_code")


def decide(m, jobs, earlier=()):
    """m: inbox message dict; jobs: {id: job record}; earlier: unread/held messages that arrived before m.
    -> (decision, rule, reason)"""
    frm, kind, subj = str(m.get("from", "")), m.get("kind", ""), str(m.get("subject", ""))
    na = bool(m.get("needs_ack")) or "NEEDS-ACK" in subj
    if frm.startswith("discord-"):
        return NOW, "R0", "Owner on Discord"
    if frm == "presence-supervisor":
        if re.search(r"listening again|resolved", subj, re.I) and not na:
            return ACK, "R3", "presence alert withdrawn by its sender"
        if re.match(rf"{re.escape(ME)}\b", subj):
            return NOW, "R0", "alert about this session"
    jm = JOB_RE.match(subj) if frm == "agent-sync-jobs" else None
    if jm:
        jid, outcome = jm.groups(); j = jobs.get(jid)
        if outcome != "DONE":
            return SETTLE, "R5", f"job {outcome}"
        if na or kind != "handoff":
            return DIGEST, "R9", "DONE notice with unusual flags"
        if j is None:
            return DIGEST, "R2", "DONE, no job record: cannot check the chain"
        if exit_code(j) not in (0, "0"):
            return SETTLE, "R5", f"DONE notice but exit code {exit_code(j)}"
        succ = successors(jobs, jid, at=str(m.get("time", "")) or None)
        held = [s["id"] for s in succ if s.get("status") not in LIVE]
        if succ and not held:
            return ACK, "R1", "DONE exit 0, successor " + ",".join(s["id"] for s in succ)[:80] + " continues the chain"
        if succ and held:
            return DIGEST, "R2", "DONE, but successor not live: " + ",".join(held)[:80]
        if jid.startswith("ct-"):
            return DIGEST, "R2c", "headless task ended: result line goes in the digest"
        return DIGEST, "R2", "DONE, end of chain: the board action may be due"
    if frm == "progress-watch":
        ok, bad = WATCH_OK.match(subj), WATCH_BAD.match(subj)
        if ok and not na:
            return ACK, "R4", "watch recovered (also closes its pending OVERDUE notice)"
        if bad:
            w = bad.group(1)
            if w == "runner":
                return SETTLE, "R5", "job runner itself is unhealthy"
            j = jobs.get(w) or jobs.get(re.sub(r"^ct-", "", w))
            if j and j.get("status") == "done" and exit_code(j) in (0, "0"):
                return ACK, "R4b", "watch fired but its job has since ended with exit 0"
            return (SETTLE if na and bad.group(2) != "OVERDUE" else DIGEST), "R6", "watch " + bad.group(2)
    if kind == "info" and not na:
        return ACK, "R7", "information only"
    if re.search(r"\busage (notice|update|report)\b", subj, re.I) and not na:
        return ACK, "R7", "usage notice"
    if na and kind in ("alert", "request", "escalate", "external"):
        return SETTLE, "R8", "needs an answer"
    return DIGEST, "R9", "other mail"


def pair_closes(m, pending):
    """ids of pending messages that message m withdraws (R3/R4): the sender's own earlier alert about the same subject"""
    frm, subj = str(m.get("from", "")), str(m.get("subject", ""))
    out = []
    if frm == "presence-supervisor" and re.search(r"listening again|resolved", subj, re.I):
        who = subj.split()[0] if subj.split() else ""
        out = [p["id"] for p in pending if p.get("from") == frm and str(p.get("subject", "")).startswith(who + " is not listening")]
    ok = WATCH_OK.match(subj) if frm == "progress-watch" else None
    if ok:
        out = [p["id"] for p in pending if p.get("from") == frm and (WATCH_BAD.match(str(p.get("subject", ""))) or [None, None])[1] == ok.group(1)]
    return out


def stop_guard_blocks(unread, held_ids, delivered_ids, jobs, waiter_alive=True):
    """Should the Stop hook refuse to end the turn? -> (bool, text). unread: unread inbox messages.
    Held (digest) mail no longer blocks: that defeats the coalescing (82 extra turns in 1.4 days). Blocks only when
    the waiter is dead, or a NOW/SETTLE message was already shown to the model and is still unacked."""
    if not waiter_alive:
        return True, "inbox waiter is not running: check state/claude_hook_waiter_*.log, then read the inbox"
    left = [m for m in unread if m["id"] in delivered_ids and m["id"] not in held_ids
            and decide(m, jobs)[0] in (NOW, SETTLE)]
    if left:
        return True, "%d delivered message(s) still unacked: %s" % (len(left), ", ".join(m["id"] for m in left[:5]))
    return False, ""


def digest_line(m, jobs, final_reader=None):
    """one line (<= 160 chars) per digest item; final_reader(job id) -> first line of a headless task's final.md"""
    subj = re.sub(r"^\[SIGNED ([^,\]]+), verified\]\s*", "", str(m.get("subject", "")))
    jm = JOB_RE.match(subj)
    if jm and jm.group(1).startswith("ct-") and final_reader:
        first = final_reader(jm.group(1)) or ""
        return ("%s: %s" % (subj, " ".join(first.split())))[:160]
    return ("%s: %s" % (re.sub(r"^signed:", "", str(m.get("from", ""))), subj))[:160]


def wake_text(now_items, digest_items, acked_n, tick_line):
    """the whole wake as the model sees it. With nothing actionable the model can answer in one call, no tools."""
    out = []
    if now_items:
        out.append("ACT (%d):" % len(now_items)); out += ["  " + x for x in now_items]
    if digest_items:
        out.append("DIGEST (%d, already acked by code; act only if one needs you):" % len(digest_items))
        out += ["  " + x for x in digest_items]
    out.append("STATE: " + tick_line)
    if acked_n:
        out.append("(handled in code since the last wake: %d)" % acked_n)
    if not now_items:
        out.append("If nothing above needs action, reply with one line and stop: no tick.py, no inbox, no ack calls.")
    return "\n".join(out)
