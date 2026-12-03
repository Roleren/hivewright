#!/usr/bin/env python3
"""handoff.py - write agent_sync/HANDOFF.md for coordinator before the daily /clear (token plan 2026-11-30, point 1).

Owner approved a daily /clear after the 08:00 report (2026-11-30). Run this right before asking for it; the
SessionStart hook (session_context2.sh) then injects the BRIEF part of HANDOFF.md (<= ~1.4 KB) next to the ROSTER.
Sources (read-only, no tokens): jobstat.py (running/queued/failed jobs), the board TODO/coordinator.md (WAITING ON
OWNER, READY, dated Owner decisions in DONE/Archive), operations/digest.json (usage), the inbox (unread count) and an
optional agent-written HANDOFF_NOTES.md (<= 8 lines: what is in my head and in no file).
HANDOFF.md layout: '## BRIEF' (injected at session start) then '## DETAIL' (<= 80 lines total; read on demand).
2026-12-01: reads the ops.py state store directly (the board is only the fallback), DETAIL is tables, and it lists the
live sub-agents / headless tasks with the file that holds their prompt (reconcile.py), so a restart after /clear or a
session loss needs no search (process review action 9).
Usage: handoff.py [--print] [--consume-notes]   (notes are kept unless --consume-notes renames them to .used_<time>)
"""
import json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
BOARD = os.path.join(C.INSTANCE, "TODO", C.COORDINATOR + ".md")
DIGEST = C.DIGEST
OUT = os.path.join(C.INSTANCE, "HANDOFF.md")
NOTES = os.path.join(C.INSTANCE, "HANDOFF_NOTES.md")
INBOX = os.path.join(C.STATE_DIR, "inbox", C.COORDINATOR, "new")
MAXLINES = 80
BRIEF_MAX = 1400


def cut(s, n):
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def sections(path):
    """board -> {heading: [lines]} (top-level '- ' / 'N. ' items and indented log lines kept as they are)"""
    out, cur = {}, None
    try:
        lines = open(path, errors="replace").read().splitlines()
    except OSError:
        return out
    for l in lines:
        if l.startswith("## "):
            cur = l[3:].strip(); out[cur] = []
        elif cur and l.strip():
            out[cur].append(l)
    return out


def sec(secs, prefix):
    for k, v in secs.items():
        if k.upper().startswith(prefix):
            return v
    return []


def items(lines):
    return [re.sub(r"^\s*(- |\d+\. )", "", l) for l in lines if re.match(r"^(- |\d+\. )", l)]


STAMP = re.compile(r"\((\d\d:\d\d) (\d\d?) ([A-Z][a-z]{2})\)|^- (\d\d:\d\d) ")
MON = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}


def decisions(secs, n):
    """dated board lines that record a Owner decision/answer, newest first"""
    hits = []
    for k, v in secs.items():
        for i, l in enumerate(v):
            if not any(x in l.lower() for x in C.OWNER_ALIASES):
                continue
            m = STAMP.search(l)
            if not m:
                continue
            if m.group(1):
                key = (MON.get(m.group(3), 0), int(m.group(2)), m.group(1))
            else:
                t = datetime.now(timezone.utc)
                key = (t.month, t.day, m.group(4))  # DONE today lines: '- HH:MM ...' (today)
            txt = STAMP.sub("", l, count=1).strip(" -")
            if not any(x in txt[:45].lower() for x in C.OWNER_ALIASES):
                continue                            # Owner must be the actor, not a passing mention
            hits.append((key, i, (m.group(1) or m.group(4)), txt))
    hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
    return [(t, txt) for _, _, t, txt in hits[:n]]


def jobs():
    try:
        out = subprocess.run([sys.executable, os.path.join(D, "jobstat.py"), "--owner", C.COORDINATOR,
                              "--max-bytes", "1500"], capture_output=True, text=True, timeout=20).stdout
    except Exception as e:
        return [f"(jobstat failed: {e})"], []
    lines = [l for l in out.splitlines() if l.strip() and not l.startswith("(")]
    brief = []
    for l in lines:
        if l.startswith("  "):
            jid = l.split()[0]
            meta = l.split("|")[0].strip()
            brief.append(cut(meta, 60) if jid else "")
        else:
            brief.append("#" + cut(l.split("(")[0], 40))
    return lines, brief


def usage():
    try:
        d = json.load(open(DIGEST))
        u = d["usage"][C.COORDINATOR]
        return "usage 5h %s%% | week %s%% (resets %s) | digest %s" % (
            u.get("five_hour"), u.get("week"), str(u.get("week_resets", "?"))[:16], d.get("generated", "?")[:16])
    except Exception:
        return "usage: (digest unreadable)"


def ops_view():
    """-> (waiting newest first [(id, on, text, since)], ready [(id, prio, title)], decisions [(hh:mm d Mon, by, text)],
    counts) from the ops.py state store; None when it is unavailable (then the board file is parsed)."""
    try:
        if D not in sys.path:
            sys.path.insert(0, D)
        import ops
        ts = ops.order(ops.load("tasks"))
        ws = sorted([w for w in ops.load("waiting") if w.status == "open"], key=lambda w: w.since, reverse=True)
        ds = sorted(ops.load("decisions"), key=lambda d: d.utc, reverse=True)
        if not ts and not ws:
            return None
        return ([(w.id, w.on or C.OWNER_NAME, w.item, w.since[5:16].replace("T", " ")) for w in ws],
                [(t.id, t.priority, t.title, t.next) for t in ts if t.status == "ready"],
                [(ops.hm(d.utc).strip("()"), C.OWNER_NAME if d.by.lower() in C.OWNER_ALIASES else d.by, d.text) for d in ds[:8]],
                {s: sum(1 for t in ts if t.status == s) for s in ops.STATUSES})
    except Exception:
        return None


def row(cells):
    return "| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |"


def table(head, rows):
    return [row(head), row(["---"] * len(head))] + [row(r) for r in rows]


def main():
    now = datetime.now(timezone.utc)
    v = ops_view()
    if v:
        waiting, ready, dec, counts = v
    else:                                               # fallback: parse the generated board
        secs = sections(BOARD)
        waiting = [(w.split()[0], C.OWNER_NAME, w, "") for w in items(sec(secs, "WAITING"))]
        ready = [(r.split()[0], "", r, "") for r in items(sec(secs, "READY"))]
        dec = [(t, C.OWNER_NAME, x) for t, x in decisions(secs, 6)]
        counts = {}
    jl, jb = jobs()
    unread = len([f for f in os.listdir(INBOX) if f.endswith(".json")]) if os.path.isdir(INBOX) else 0
    notes, nstamp = [], ""
    if os.path.exists(NOTES) and time.time() - os.path.getmtime(NOTES) < 36 * 3600:   # older notes are stale
        nstamp = time.strftime("%d %b %H:%M", time.gmtime(os.path.getmtime(NOTES)))
        notes = [l.rstrip() for l in open(NOTES, errors="replace") if l.strip() and not l.startswith("#")][:8]
    ag, flags = [], []
    try:
        import reconcile
        ag = reconcile.agents_report()
        res = reconcile.run(apply=False)
        flags = res["flags"] + [f"NOROW job {j}" for j in res["norow"]]
    except Exception as e:
        flags = [f"(reconcile unavailable: {cut(e, 80)})"]
    live = [l for k, l in ag if k == "live"]
    tasks = [l for k, l in ag if k == "task"]

    # ---- BRIEF (injected at SessionStart): one line per topic
    run_ids, cur = [], ""
    for l in jb:
        if l.startswith("#"):
            cur = l[1:].split()[0] if l[1:].split() else ""
        elif l and cur == "RUNNING":
            run_ids.append(l)
        elif l and cur.startswith("FAILED"):
            run_ids.append("FAILED " + l)
    mine = [w for w in waiting if w[1].lower() in C.OWNER_ALIASES]
    b = [f"HANDOFF {now:%Y-%m-%d %H:%M} UTC (handoff.py; detail: agent_sync/HANDOFF.md; board: ops.py next|list)",
         usage() + f" | inbox unread {unread}" + (f" | rows: running {counts.get('running', '?')}, ready {counts.get('ready', '?')}" if counts else ""),
         "JOBS: " + "; ".join(cut(x, 34) for x in run_ids[:5]) + (f" +{len(run_ids) - 5}" if len(run_ids) > 5 else ""),
         f"SUB-AGENTS live {len(live)}, headless tasks {len(tasks)}: " + "; ".join(cut(x.split(" | ")[0], 42) for x in (live + tasks)[:4])
         + " (prompts: HANDOFF.md DETAIL)",
         f"WAITING ON {C.OWNER_NAME.upper()} {len(mine)}: " + "; ".join(f"{w[0]} {cut(w[2], 40)}" for w in mine[:3])
         + (f" | +{len(mine) - 3} older (ops.py list / TODO doc)" if len(mine) > 3 else ""),
         "NEXT: " + " | ".join(f"{i}. {r[0]} {cut(r[2], 50)}" for i, r in enumerate(ready[:3], 1)),
         "LAST DECISIONS: " + " | ".join(f"{t} {cut(x, 60)}" for t, _, x in dec[:3])]
    if flags:
        b.append(f"BOARD FLAGS {len(flags)}: " + "; ".join(cut(f, 60) for f in flags[:3]))
    if notes:
        b.append(f"NOTES ({nstamp} UTC): " + " | ".join(cut(x, 100) for x in notes[:3]))
    brief = "\n".join(b)
    if len(brief.encode()) > BRIEF_MAX:
        brief = brief.encode()[:BRIEF_MAX - 3].decode("utf8", "ignore") + "…"

    # ---- DETAIL (read on demand): tables
    det = ["## DETAIL", "### Jobs"] + [cut(l, 110) for l in jl[:10]]
    if ag:
        det += ["### Sub-agents and headless tasks (restart = re-launch with the same prompt)"]
        det += table(["Kind", "Who / what | state | where the prompt is"], [[k, cut(l, 200)] for k, l in ag[:12]])
        det.append("Sub-agent transcripts are under ~/.claude/projects/; all records: reconcile.py agents")
    det += ["### Waiting (newest first)"] + table(["ID", "On", "Asked", "Question"], [[w[0], w[1], w[3], cut(w[2], 10**9)] for w in waiting[:6]])
    if len(waiting) > 6:
        det.append("older: " + " ".join(w[0] for w in waiting[6:]) + "  (ops.py show wN)")
    det += ["### Next (READY, in order)"] + table(["ID", "P", "Task"], [[r[0], r[1], cut(r[2], 120)] for r in ready[:6]])
    det += ["### Last decisions"] + table(["When", "By", "Decision"], [[t, by, cut(x, 130)] for t, by, x in dec[:5]])
    if flags:
        det += ["### Board flags (reconcile.py)"] + ["- " + cut(f, 200) for f in flags[:8]]
    if notes:
        det += ["### Notes (HANDOFF_NOTES.md, agent-written)"] + ["- " + cut(x, 200) for x in notes]
    det += ["### After /clear", "tick.py (inbox, jobs, usage, reconcile, doc); MEMORY.md is auto-loaded; nothing else needs re-reading."]
    text = [f"# {C.COORDINATOR} HANDOFF (generated by handoff.py; notes go to HANDOFF_NOTES.md)", "", "## BRIEF",
            brief, ""] + det
    text = text[:MAXLINES]
    tmp = OUT + ".tmp"
    open(tmp, "w").write("\n".join(text) + "\n")
    os.replace(tmp, OUT)
    if notes and "--consume-notes" in sys.argv:
        os.replace(NOTES, NOTES + time.strftime(".used_%Y%m%dT%H%M%SZ", time.gmtime()))
    if "--print" in sys.argv:
        print("\n".join(text))
    else:
        print(f"wrote {OUT}: {len(text)} lines, {os.path.getsize(OUT)} bytes, brief {len(brief.encode())} bytes")


if __name__ == "__main__":
    main()
