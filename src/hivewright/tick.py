#!/usr/bin/env python3
"""tick.py - one page (<= 3.4 KB) for an autonomous coordinator tick (token plan 2026-11-30, point 2).

Replaces the 4-8 calls "inbox -> job list -> RUNNING checks -> board -> DIGEST -> memory" with ONE read-only call:
  INBOX   unread messages (sender, kind, subject; NEEDS-ACK first) + what wake_triage.py auto-acked / holds since last tick
  JOBS    jobstat.py --owner coordinator (running, queued heads, failed 24 h)
  USAGE   my 5h/week usage + pace and digest FLAGS (operations/digest.json, written every 15 min by ops-digest)
  API     prepaid API-key spend: today vs the 25 USD day cap, since credit.json as_of, % of credit (api_guard.py status)
  SWEEP   postclear_sweep.py --no-status --quiet-clean (dry run; silent when no process findings; TICK_SWEEP=0 skips)
  BOARD   from ops.py (source of truth): RUNNING/WAITING/READY counts, waiting + READY heads; hand-edit flag
  MEMORY  MemAvailable now vs the 80 GB reserve, claude-mem-guard job state + last guard action
  RECONCILE  reconcile.py --apply --brief: rows closed because their job / sub-agent ended, stale rows, jobs with no row
  DOC     TODO doc: next due time, or the prepared update to send (todo_doc/auto_publish.py; cadence in todo_doc/config.json: 30 min on real change, quiet 21-05 UTC)
No tokens, no writes except the since-last-tick marker state/tick_last.json and, when the doc update is due,
todo_doc's collect/plan files. Usage: tick.py [--no-mark (also: doc status only)] [--no-doc] [--max-bytes N]
"""
import glob, json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
AGENT = C.COORDINATOR
INBOX = os.path.join(C.STATE_DIR, "inbox", AGENT, "new")
TRIAGE_LOG = os.path.join(C.STATE_DIR, f"wake_triage_{AGENT}.log")
PENDING = os.path.join(C.STATE_DIR, f"wake_triage_pending_{AGENT}.json")
MARK = os.path.join(C.STATE_DIR, "tick_last.json")
BOARD = os.path.join(C.INSTANCE, "TODO", f"{AGENT}.md")
DIGEST = C.DIGEST
GUARD_LOG = C.GUARD_LOG
# TODO doc 2-hourly update (token plan 7-9, 2026-11-30): auto_publish.py prepares it when due; --no-doc / TICK_DOC=0 skip
DOC_SCRIPT = C.TODO_DOC_SCRIPT   # optional; empty = no doc step
MAXB = 3400                     # 3000 -> 3400 on 2026-12-02 for the API + SWEEP blocks (w68)
NOW = time.time()


def cut(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def rj(p, d=None):
    try:
        return json.load(open(p))
    except Exception:
        return d


def ago(t):
    s = NOW - t
    return f"{s/60:.0f}m" if s < 5400 else f"{s/3600:.1f}h"


def inbox(last):
    out = []
    ms = [m for m in (rj(f) for f in sorted(glob.glob(os.path.join(INBOX, "*.json")))) if isinstance(m, dict)]
    ms.sort(key=lambda m: (not m.get("needs_ack"), not str(m.get("from", "")).startswith("discord-"), m.get("id", "")))
    out.append(f"INBOX unread {len(ms)}" + ("" if ms else " (clean)"))
    for m in ms[:8]:
        frm = re.sub(r"^signed:", "", str(m.get("from", "")))
        flag = " NEEDS-ACK" if m.get("needs_ack") else ""
        subj = re.sub(r"^\[SIGNED [^\]]*\]\s*", "", str(m.get("subject", "")))
        out.append(f"  {m.get('id','')[9:15]}-{m.get('id','')[-6:]} {frm} ({m.get('kind')}{flag}): {cut(subj, 95)}")
    if len(ms) > 8:
        out.append(f"  +{len(ms)-8} more (agent_sync.py inbox --agent {AGENT})")
    # wake_triage activity since the last tick
    auto, held = [], rj(PENDING, {}) or {}
    try:
        for l in open(TRIAGE_LOG, errors="replace").readlines()[-400:]:
            p = l.rstrip("\n").split("\t")
            if len(p) >= 4 and p[0] > last and p[1] == "AUTOACK":
                auto.append(p[3])
    except OSError:
        pass
    if auto:
        out.append(f"  auto-acked since last tick: {len(auto)}: " + "; ".join(cut(a, 60) for a in auto[-4:]))
    pend = held.get("pending", []) if isinstance(held, dict) else []
    if pend:
        out.append(f"  held by wake_triage (coalescing): {len(pend)}")
    return out


def jobs():
    try:
        r = subprocess.run([sys.executable, os.path.join(D, "jobstat.py"), "--owner", AGENT, "--max-bytes", "1100"],
                           capture_output=True, text=True, timeout=20).stdout
    except Exception as e:
        return [f"JOBS (jobstat failed: {e})"]
    lines = [l for l in r.splitlines() if l.strip() and not re.match(r"^\(\d+ bytes\)$", l.strip())]
    return ["JOBS " + (lines[0] if lines else "none")] + ["  " + cut(l, 118) for l in lines[1:]]


def usage():
    d = rj(DIGEST, {}) or {}
    u = (d.get("usage") or {}).get(AGENT, {})
    gen = d.get("generated", "")
    try:
        age = ago(datetime.fromisoformat(gen.replace("Z", "+00:00")).timestamp())
    except Exception:
        age = "?"
    line = (f"USAGE 5h {u.get('five_hour','?')}% | week {u.get('week','?')}% (resets {str(u.get('week_resets','?'))[:16]})"
            f" | {u.get('pace_word', '')} | digest {age} old")
    out = [line]
    flags = [f for f in (d.get("flags") or []) if not (f.startswith("IDLE CAPACITY") and os.path.exists(os.path.join(D, "capacity.py")))]
    if flags:                     # (IDLE CAPACITY heuristics of ops_digest superseded by the capacity.py line below, 2026-12-03)
        out.append("  FLAGS: " + "; ".join(cut(f, 80) for f in flags[:4]))
    try:   # urgency_enforcement_20261203: idle-capacity / aging line (capacity.py; fail-open, revert = .bak_20261203_urgency)
        c = subprocess.run([sys.executable, os.path.join(D, "capacity.py"), "line", "--max", "450"],
                           capture_output=True, text=True, timeout=10).stdout.strip()
        if c:
            out.append("  " + c)
    except Exception:
        pass
    return out


def api_line():
    """API-key spend (2026-12-02, Owner w68): api_guard.py status, one line."""
    try:
        r = subprocess.run([sys.executable, os.path.join(D, "api_guard.py"), "status"], capture_output=True, text=True,
                           timeout=10).stdout.strip()
        return [cut(r, 160)] if r else []
    except Exception as e:
        return [f"API (guard failed: {cut(e, 80)})"]


def sweep():
    """process sweep (2026-12-02, Owner w68): report-only here; the runner job process-sweep applies every 30 min."""
    try:
        r = subprocess.run([sys.executable, os.path.join(D, "postclear_sweep.py"), "--no-status", "--quiet-clean",
                            "--max-lines", "6"], capture_output=True, text=True, timeout=20).stdout
        lines = [l for l in r.splitlines() if l.strip()]
        return (["SWEEP " + lines[0]] + ["  " + cut(l.strip(), 120) for l in lines[1:]]) if lines else []
    except Exception as e:
        return [f"SWEEP failed: {cut(e, 80)}"]


def board():
    """BOARD block from the ops.py state store (source of truth since 2026-11-30); the markdown board is the fallback."""
    try:
        if D not in sys.path:
            sys.path.insert(0, D)
        import ops
        ts = ops.order(ops.load("tasks"))
        ws = [w for w in ops.load("waiting") if w.status == "open"]
        if not ts and not ws:
            raise ValueError("empty ops state")
        run = [t for t in ts if t.status == "running"]
        r = [t for t in ts if t.status == "ready"]
        mt = [os.path.getmtime(ops.path(n)) for n in ("tasks", "waiting", "decisions", "log") if os.path.exists(ops.path(n))]
        age = ago(max(mt)) if mt else "?"
        out = [f"BOARD ops.py (last change {age} ago) RUNNING {len(run)}, WAITING {len(ws)}, READY {len(r)}"]
        out += ["  W: " + cut(f"{w.id} {w.item}", 110) for w in ws[:3]]
        out += [f"  R{i}: " + cut(f"{t.id} [{t.priority}] {t.title}", 110) for i, t in enumerate(r[:3], 1)]
        # the board file is generated: flag a hand edit (ops.py saves it as .handedit_* at its next render)
        try:
            shaf = os.path.join(ops.sdir(), "board.sha")
            rec = open(shaf).read().split()
            if rec[1:2] == [os.path.abspath(BOARD)] and ops.sha(open(BOARD, encoding="utf8", errors="replace").read()) != rec[0]:
                out.append("  BOARD FILE HAND-EDITED since the last render: use ops.py verbs (next write saves the edit as .handedit_*)")
        except (OSError, IndexError):
            pass
        return out
    except Exception as e:
        return board_md() + [f"  (ops.py unavailable: {cut(e, 80)}; read the markdown board)"]


def board_md():
    secs, cur = {}, None
    try:
        for l in open(BOARD, errors="replace"):
            if l.startswith("## "):
                cur = l[3:].strip().upper(); secs[cur] = []
            elif cur and re.match(r"^(- |\d+\. )", l):
                secs[cur].append(re.sub(r"^(- |\d+\. )", "", l.strip()))
    except OSError:
        return ["BOARD unreadable"]
    w = next((v for k, v in secs.items() if k.startswith("WAITING")), [])
    r = next((v for k, v in secs.items() if k.startswith("READY")), [])
    mtime = ago(os.path.getmtime(BOARD))
    out = [f"BOARD (updated {mtime} ago) WAITING {len(w)}, READY {len(r)}"]
    out += ["  W: " + cut(x, 110) for x in w[:3]]
    out += [f"  R{i}: " + cut(x, 110) for i, x in enumerate(r[:3], 1)]
    return out


def memory():
    try:
        kb = int(re.search(r"MemAvailable:\s+(\d+)", open("/proc/meminfo").read()).group(1))
        gb = kb // 1048576
    except Exception:
        gb = -1
    j = rj(os.path.join(C.STATE_DIR, "jobs", "claude-mem-guard.json"), {}) or {}
    alive = "?"
    pid = j.get("pid")
    if pid:
        alive = "alive" if os.path.exists(f"/proc/{pid}") else "DEAD pid"
    last = ""
    try:
        with open(GUARD_LOG, "rb") as f:
            f.seek(0, 2); f.seek(max(0, f.tell() - 2048))
            ll = f.read().decode("utf8", "replace").strip().splitlines()
        if ll:
            try:
                t = datetime.strptime(ll[-1][:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
                last = f"{ago(t)} ago: " + cut(ll[-1][21:], 90)
            except ValueError:
                last = cut(ll[-1], 110)
    except OSError:
        pass
    warn = " BELOW 80 GB RESERVE" if 0 <= gb < 80 else (" (< 100 GB: no new heavy jobs)" if 0 <= gb < 100 else "")
    return [f"MEMORY MemAvailable {gb} GB{warn} | mem-guard {j.get('status','?')} {alive}"
            + (f" | last guard action: {last}" if last else "")]


def reconcile(mark):
    """board reconciler (reconcile.py): closes rows whose linked job / sub-agent ended, flags stale rows; silent when
    the board is in step. With --no-mark it only reports."""
    try:
        r = subprocess.run([sys.executable, os.path.join(D, "reconcile.py"), "--brief"] + (["--apply"] if mark else []),
                           capture_output=True, text=True, timeout=60)
        return [cut(l, 230) for l in r.stdout.splitlines() if l.strip()][:4]
    except Exception as e:
        return [f"RECONCILE failed: {cut(e, 100)}"]


def doc(mark):
    """TODO doc block: with the tick marker -> 'tick' (prepares the update when due), else 'status' (no writes)."""
    try:
        r = subprocess.run([sys.executable, DOC_SCRIPT, "tick" if mark else "status"],
                           capture_output=True, text=True, timeout=150)
        lines = [l.rstrip() for l in r.stdout.splitlines() if l.strip()][:3]
    except Exception as e:
        lines = [f"DOC check failed: {e}"]
    return [cut(l, 420) if i == 0 else "  " + cut(l, 420) for i, l in enumerate(lines)] or ["DOC (no output)"]


def main():
    maxb = int(sys.argv[sys.argv.index("--max-bytes") + 1]) if "--max-bytes" in sys.argv else MAXB
    m = rj(MARK, {}) or {}
    last = m.get("last", "")
    nowiso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    head = f"TICK {nowiso[:16].replace('T', ' ')} UTC" + (f" (last tick {last[11:16]})" if last else "")
    blocks = [[head], inbox(last), jobs(), usage() + api_line(), memory()]
    if os.environ.get("TICK_SWEEP", "1") != "0":
        sw = sweep()
        if sw:
            blocks.append(sw)
    if "--no-doc" not in sys.argv and os.environ.get("TICK_DOC", "1") != "0":
        blocks.append(doc("--no-mark" not in sys.argv))
    if os.environ.get("TICK_RECONCILE", "1") != "0":
        rc = reconcile("--no-mark" not in sys.argv)      # before the board block, so its counts are already reconciled
        if rc:
            blocks.append(rc)
    blocks.append(board())
    text = ""
    for b in blocks:                     # keep whole blocks while they fit; the board head is the first to go
        t = "\n".join(b) + "\n"
        if len((text + t).encode()) > maxb:
            text += cut(b[0], 80) + " (cut: page > %d B)\n" % maxb
            continue
        text += t
    sys.stdout.write(text)
    if "--no-mark" not in sys.argv:
        tmp = MARK + ".tmp"
        json.dump(dict(last=nowiso), open(tmp, "w"))
        os.replace(tmp, MARK)


if __name__ == "__main__":
    main()
