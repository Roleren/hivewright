#!/usr/bin/env python3
"""capacity.py - ENFORCED idle-capacity + aging check for coordinator (urgency_enforcement_20261203, Owner 12-03:
"we dont want it to be some stupid memory you just ignore, we need safe / smart rules").

Token-free and read-only (apart from its own state files). It answers one question for the hooks coordinator sees:
"is a worker with its OWN quota idle while READY rows fit it, and for how long?" plus aging of READY P0/P1 rows and of
items waiting on Owner. Hooks that print it: session_context2.sh (SessionStart, full), recall_hook2.py
(UserPromptSubmit, level >= 2, rate-limited), state_line.py (every wake / heartbeat text), tick.py (CAPACITY line),
stop_guard.sh (`capacity.py stop`: refuses ONE turn end per 45 min at level 3, see below).

Workers (rules from memory budget-and-pacing.md / codex-workers.md / peers-and-channels.md):
  remote-claude  own account (Sonnet). Free when week < 80 % (the owner's stop rule) and no open task: the newest task mail to
              it (to_external/remote-claude, not a daily status request) is older than its newest DONE-like reply, or > 24 h
              old. Read-only data, no sheet writes -> verify/check/sweep/classify/compare/literature rows.
  codex       ChatGPT quota (codex_quota.py). Free when not exhausted, weekly < 90 % (or the weekly reset has passed:
              then 'probe'), and no codex job running (digest.json idle_detail). -> bug/fix/port/test/rename/code rows.
  api         prepaid key, 25 USD/day without asking (api_guard.py). Counts as free only when coordinator is OVER its
              weekly pace (that is when the routing rule sends bulk there) and >= 15 USD of today's cap is unused.
  ultra       coordinator's own pool (sub-agents, claude_task Fable/Opus). Only reported as free when UNDER pace by
              > 10 points (never an alarm by itself: same pool as the session).
Levels: 0 nothing; 1 idle < 30 min; 2 idle 30 min - 3 h, or an aging alarm; 3 idle >= 3 h (or >= 1 h for remote-claude
while coordinator is over pace). The idle clock starts at the evidence (remote-claude: its last DONE-like reply / last
task mail; codex/api: first time this script saw it free), persisted in state/capacity_state.json.

Usage:
  capacity.py line           one line (or nothing at level 0)        capacity.py brief   level + dispatch list (<= 8 lines)
  capacity.py json           full result                              capacity.py stop    stop_guard check (see below)
  capacity.py snooze H "why" silence the stop block for H hours (<= 8), logged in state/capacity_events.tsv
  capacity.py unsnooze
stop: prints a block reason and exits 2 only when level 3, not snoozed, not disabled, the last block was >= 45 min ago
and the Stop event is not already a re-entry (stop_hook_active); repeat blocks for the SAME idle episode back
      off 45 -> 90 -> 180 -> 240 min (token-cost cap); a new episode (dispatch, then idle again) starts at 45 min. Otherwise prints nothing, exit 0.
Disable everything: env CAPACITY_GUARD=off or file state/capacity_guard.off (stop only: state/capacity_stop.off).
Every failure prints nothing and exits 0 (fail open). Test env: CAP_NOW (epoch), CAP_STATE, CAP_DIGEST, CAP_MAIL,
CAP_INBOX (comma dirs), CAP_CODEX_JSON, OPS_STATE, CLAUDE_API_DIR.
"""
import glob, json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
NOW = float(os.environ.get("CAP_NOW") or time.time())
ST = os.environ.get("CAP_STATE") or C.STATE_DIR
DIGEST = os.environ.get("CAP_DIGEST") or C.DIGEST
MAIL = os.environ.get("CAP_MAIL") or os.path.join(C.MAILBOX or os.path.join(C.STATE_DIR, "mailbox"), "to_external", C.REMOTE_WORKER)
INBOX = (os.environ.get("CAP_INBOX") or ",".join(os.path.join(C.STATE_DIR, "inbox", C.COORDINATOR, s) for s in ("new", "done"))).split(",")
STATE_F, SNOOZE_F, EVENTS_F = (os.path.join(ST, f) for f in ("capacity_state.json", "capacity_snooze.json", "capacity_events.tsv"))
CACHE_F = os.path.join(ST, "capacity_cache.json")
CACHE_S = 120
STOP_EVERY = 45 * 60
PROJECT_KEY = C.PROJECT_KEY
REMOTE_CLAUDE_WEEK_STOP = 80
CODEX_WEEK_STOP = 90
API_TASKS = os.environ.get("API_TASKS_DIR") or os.path.join(C.INSTANCE, "api_tasks")
API_DAY_CAP = float(os.environ.get("API_DAY_CAP_USD", "25"))

ROUTINE = re.compile(r"status request|daily status|addendum|^cancel|^rule:|folder (moved|restored)", re.I)
TID = re.compile(r"\b(T\d{2,4})\b", re.I)   # task ids in subjects/bodies
ACKED_ID = re.compile(r"\bT\d{2,4}\s+(accepted|received|noted|thanks)\b", re.I)   # 'T138 accepted; next: T140' = T138 not (re)assigned
TASKISH = re.compile(r"\b(T\d{2,4}|t\d{3,4}(-\d+)?|task)\b", re.I)
DONEISH = re.compile(r"\b(done|complete[d]?|finished|delivered|final report|results? ready|idle|no (open )?task|"
                     r"weekly limit reset|back to normal)\b", re.I)
# dispatch fit (title + next of a READY row). COORDINATOR = needs me / Owner (never suggested to a worker).
_O = re.escape(C.OWNER_NAME)
COORDINATOR = re.compile(C.get("capacity", "coordinator_only_regex",
                               r"with " + _O + r"|" + _O + r" (decides|to )|install|site-library|\bgate\b|push|merge .*master|"
                               r"deploy|release|credential"), re.I)
WRITES = re.compile(r"rebuild|remove|apply|re-?trim|install|publish|wire|delete|regenerat|prebuild|refresh|resume|"
                    r"rename|fix\b|port\b", re.I)          # remote-claude is read-only: rows that write are never its
INFRA = re.compile(r"hook|watch|AGENTS\.md|todo_doc|board|coordinator restart|runner", re.I)
# worker -> regex over a READY row's title + next step; override per site with [capacity].fit = {worker = "regex"}
_FIT_DEFAULT = {
    C.REMOTE_WORKER: r"verif|check|sweep|compar|classif|audit|scan|confirm|literature|paper|annotat|metadata|duplicate|"
                     r"mismatch|inconsisten",
    "codex": r"\bbug|fix|port\b|refactor|rename|test|code|signature|guard|C\+\+|reproduce",
    "api": r"suggestion|classif|extract|annotat|curation|literature|review|sweep",
    "job": r"prebuild|rebuild|cache|refresh|regenerat|recount|resume|measure",
}
FIT = [(w, re.compile(rx, re.I)) for w, rx in (C.get("capacity", "fit", None) or _FIT_DEFAULT).items()]
HOW = {C.REMOTE_WORKER: "python3 agent_sync.py external reply --from " + C.COORDINATOR + " --to " + C.REMOTE_WORKER + " --subject 'T<n> <row>' --body '<spec, inputs, output path, read-only>'",
       "codex": "job add ... -- bash codex_task.sh <id> <prompt> read-only",
       "api": "job add ... -- bash api_task.sh <id> <prompt> --model sonnet --max-usd 3",
       "ultra": "Agent (background) / claude_task.sh <id> <prompt> --model fable"}


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts(s):
    """ISO-ish string -> epoch (None on failure)"""
    if not s:
        return None
    s = str(s).strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(s[:19 if fmt.endswith("S") else 16], fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    return None


def ago(t):
    s = max(0, NOW - t)
    return f"{s/60:.0f}m" if s < 5400 else (f"{s/3600:.1f}h" if s < 172800 else f"{s/86400:.1f}d")


def rj(p, d=None):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return d


def wj(p, obj):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".%d.tmp" % os.getpid()
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, p)
    except Exception:
        pass


def disabled(stop=False):
    if os.environ.get("CAPACITY_GUARD", "").lower() == "off" or os.path.exists(os.path.join(ST, "capacity_guard.off")):
        return True
    return stop and os.path.exists(os.path.join(ST, "capacity_stop.off"))


# ------------------------------------------------------------------ sources
def coordinator_pace(dg):
    u = (dg.get("usage") or {}).get(C.COORDINATOR) or {}
    w, r = u.get("week"), ts(u.get("week_resets"))
    if w is None or r is None or r < NOW:
        return dict(week=w, word="?", allowance=None, target=None)
    left = r - NOW
    frac = min(max(1 - left / (7 * 86400), 0), 1)
    target = 90 * frac
    word = "on" if abs(w - target) <= 10 else ("over" if w > target else "under")
    return dict(week=w, word=word, target=round(target), days_left=round(left / 86400, 1),
                allowance=round((95 - w) / max(left / 86400, 0.25), 1))


def remote_claude(dg):
    u = (dg.get("usage") or {}).get(C.REMOTE_WORKER) or {}
    week = u.get("week")
    if ts(u.get("week_resets")) and ts(u.get("week_resets")) < NOW:
        week = 0
    out = []
    for f in sorted(glob.glob(os.path.join(MAIL, "*.json")))[-60:]:
        m = rj(f, {}) or {}
        out.append((ts(m.get("time")) or os.path.getmtime(f), str(m.get("subject", "")), str(m.get("body", ""))))
    task = [o for o in out if not ROUTINE.search(o[1]) and TASKISH.search(o[1] + " " + o[2][:300])]
    last_task = max((o[0] for o in task), default=None)
    assigned = {}                                   # task id -> newest assignment time (subject ids, else body ids)
    for o in task:
        for i in set(TID.findall(ACKED_ID.sub("", o[1])) or TID.findall(o[2][:300])):
            assigned[i.upper()] = max(assigned.get(i.upper(), 0), o[0])
    idless = [o for o in task if not (TID.search(o[1]) or TID.search(o[2][:300]))]
    last_idless = max((o[0] for o in idless), default=None)
    sent_text = " ".join(o[1] + " " + o[2] for o in out if o[0] > NOW - 7 * 86400)
    replies = []
    for d in INBOX:
        for f in sorted(glob.glob(os.path.join(d, "*.json")))[-500:]:
            m = rj(f, {}) or {}
            if C.REMOTE_WORKER in str(m.get("from", "")):
                replies.append((ts(m.get("time")) or 0, str(m.get("subject", "")), str(m.get("body", ""))[:600]))
    replies.sort()
    last_done = max((r[0] for r in replies if DONEISH.search(r[1] + " " + r[2])), default=None)
    last_reply = replies[-1][0] if replies else None
    closed = {}                                     # id -> time of newest '<Tid> done' reply (subject only)
    for r in replies:
        if DONEISH.search(r[1]):
            for i in TID.findall(r[1]):
                closed[i.upper()] = max(closed.get(i.upper(), 0), r[0])
    open_ids = sorted((i for i, t in assigned.items() if NOW - t < 48 * 3600 and closed.get(i, 0) < t),
                      key=lambda i: assigned[i])
    open_idless = bool(last_idless and NOW - last_idless < 24 * 3600 and (not last_done or last_done < last_idless))
    open_task = bool(open_ids or open_idless)
    if open_ids:
        last_task = min(assigned[i] for i in open_ids)
    why = []
    if week is not None and week >= REMOTE_CLAUDE_WEEK_STOP:
        return dict(free=False, why=f"week {week:.0f}% >= {REMOTE_CLAUDE_WEEK_STOP}% (its stop rule)", week=week, sent_text=sent_text)
    if open_task:
        return dict(free=False, why=f"open task sent {ago(last_task)} ago" + (" (" + " ".join(open_ids[:6]) + ")" if open_ids else ""), week=week, sent_text=sent_text)
    since = max([t for t in (last_done, last_task, last_reply) if t] or [NOW])
    why = (f"week {week:.0f}%" if week is not None else "week ?") + \
        (f", last task {ago(last_task)} ago" if last_task else ", no task mail") + \
        (f", last done/status {ago(last_done)} ago" if last_done else "")
    return dict(free=True, why=why, week=week, since=since, sent_text=sent_text)


def codex(dg):
    try:
        q = json.loads(os.environ.get("CAP_CODEX_JSON") or subprocess.run(
            [sys.executable, os.path.join(D, "codex_quota.py"), "--json"], capture_output=True, text=True, timeout=5).stdout)
    except Exception:
        q = {}
    st, wk, wr = q.get("status"), q.get("weekly_used_pct"), ts(q.get("weekly_resets_utc"))
    busy = ((dg.get("idle_detail") or {}).get(C.CODEX_LABEL) or {}).get("busy")
    if st == "exhausted":
        return dict(free=False, why="exhausted until " + str(q.get("five_hour_resets_utc")))
    if busy:
        return dict(free=False, why="codex job running")
    if wr and wr < NOW:
        return dict(free=True, why="weekly reset passed since the last record: probe ('codex exec \"Reply OK.\"')")
    if wk is not None and wk >= CODEX_WEEK_STOP:
        return dict(free=False, why=f"weekly {wk:.0f}% >= {CODEX_WEEK_STOP}% (resets {q.get('weekly_resets_utc')})")
    if not q:
        return dict(free=False, why="quota unknown")
    return dict(free=True, why=f"weekly {wk}% , no codex job running")


def api(pace):
    try:
        sys.path.insert(0, D)
        import api_guard
        total, day, bal, base, asof = api_guard.figures()
    except Exception:
        return dict(free=False, why="api_guard unavailable")
    if bal is None:
        return dict(free=False, why="no credit.json")
    spent = total - base
    if spent >= 0.8 * bal:
        return dict(free=False, why="credit at 80 % stop")
    unused = API_DAY_CAP - day
    if pace.get("word") != "over":
        return dict(free=False, why=f"today ${day:.2f}/{API_DAY_CAP:.0f}; coordinator not over pace", unused=unused)
    if unused < 15:
        return dict(free=False, why=f"today ${day:.2f} used", unused=unused)
    try:                                          # an api_task.sh run in flight = busy (ledger only updates at the end)
        running = [p for p in glob.glob(os.path.join(API_TASKS, "*", "progress.log"))
                   if not os.path.exists(os.path.join(os.path.dirname(p), "exit_code"))
                   and NOW - os.path.getmtime(p) < 6 * 3600]
    except Exception:
        running = []
    if running:
        return dict(free=False, why=f"{len(running)} api task(s) running", unused=unused)
    day0 = NOW - NOW % 86400 + 6 * 3600          # API idle clock: 06:00 UTC or the last ledger line, whichever is later
    try:
        last = max((ts(l.split("\t")[0]) or 0) for l in open(api_guard.LEDGER) if l.strip())
    except Exception:
        last = 0
    return dict(free=True, why=f"${unused:.0f} of today's ${API_DAY_CAP:.0f} unused, coordinator over pace", unused=unused,
                since=min(NOW, max(day0, last)))


def board():
    try:
        sys.path.insert(0, D)
        import ops
        return ops.load("tasks"), [w for w in ops.load("waiting") if w.status == "open"]
    except Exception:
        return [], []


def fits(t):
    txt = f"{t.title} {t.next}"
    if " " not in t.title.strip():
        return ["close"]                     # bare job-name row
    if COORDINATOR.search(txt):
        return ["coordinator"]
    out = [w for w, rx in FIT if rx.search(txt)]
    if C.REMOTE_WORKER in out and (WRITES.search(t.title) or INFRA.search(txt)):
        out.remove(C.REMOTE_WORKER)
    if re.match(r"\s*(rebuild|refresh|prebuild|regenerat)", t.title, re.I):
        out = ["job"]                        # CPU job first; I queue it in one call
    return out or ["coordinator"]


# ------------------------------------------------------------------ compute
def compute():
    dg = rj(DIGEST, {}) or {}
    pace = coordinator_pace(dg)
    tasks, waits = board()
    ready = [t for t in tasks if t.status == "ready" and t.priority in ("P0", "P1", "P2")]
    workers = {C.REMOTE_WORKER: remote_claude(dg), "codex": codex(dg), "api": api(pace)}
    if pace.get("word") == "under" and pace.get("week") is not None and pace.get("target") is not None \
            and pace["target"] - pace["week"] > 10:
        workers["ultra"] = dict(free=True, why=f"week {pace['week']:.0f}% vs target {pace['target']}%: under pace")
    st = rj(STATE_F, {}) or {}
    first = st.get("first_free", {})
    sent = workers[C.REMOTE_WORKER].pop("sent_text", "")
    rows = {}
    for t in sorted(ready, key=lambda t: (t.priority, t.created)):
        for w in fits(t):
            rows.setdefault(w, []).append(t)
    # rows assigned to remote-claude but never mentioned in mail to it
    unsent = [t.id for t in tasks if t.owner == C.REMOTE_WORKER and t.status in ("ready", "running") and t.id not in sent]
    idle = []
    for w, r in workers.items():
        if not r.get("free"):
            first.pop(w, None); continue
        first.setdefault(w, NOW)
        since = min(first[w], r.get("since") or first[w])
        cand = rows.get(w if w != "ultra" else "coordinator", [])
        if w == "api":
            cand = rows.get("api", []) + rows.get("codex", [])
        if not cand:
            continue
        idle.append(dict(worker=w, since=since, why=r["why"], rows=[f"{t.id}({t.priority})" for t in cand[:4]],
                         n=len(cand)))
    st["first_free"] = first
    st["updated"] = utc(NOW)
    wj(STATE_F, st)
    # aging
    age = lambda t: NOW - (ts(t.updated) or ts(t.created) or NOW)
    aging_ready = sorted([(t.id, t.priority, age(t)) for t in ready if (t.priority == "P0" and age(t) > 4 * 3600)
                          or (t.priority == "P1" and age(t) > 24 * 3600)], key=lambda x: -x[2])
    hw = [(w.id, NOW - (ts(w.since) or NOW)) for w in waits if (w.on or C.OWNER_NAME).lower() in C.OWNER_ALIASES]
    aging_wait = sorted([x for x in hw if x[1] > 24 * 3600], key=lambda x: -x[1])
    level = 0
    for i in idle:
        d = NOW - i["since"]
        lim3 = 3600 if (i["worker"] == C.REMOTE_WORKER and pace.get("word") == "over") else 3 * 3600
        lv = 3 if d >= lim3 else (2 if d >= 1800 else 1)
        if i["worker"] == "ultra":
            lv = min(lv, 2)
        i["level"] = lv
        level = max(level, lv)
    if (aging_ready or unsent) and level < 2:     # aging waits alone stay at level 1 (true Owner items: 08:00 report)
        level = 2
    return dict(at=utc(NOW), level=level, pace=pace, idle=idle, workers={k: v.get("why") for k, v in workers.items()},
                aging_ready=aging_ready, aging_wait=aging_wait, unsent=unsent, ready=len(ready),
                close_rows=[t.id for t in rows.get("close", [])], job_rows=[t.id for t in rows.get("job", [])][:4])


def result(fresh=False):
    c = rj(CACHE_F)
    if not fresh and c and not os.environ.get("CAP_NOW") and NOW - (ts(c.get("at")) or 0) < CACHE_S:
        return c
    r = compute()
    if not os.environ.get("CAP_NOW"):
        wj(CACHE_F, r)
    return r


# ------------------------------------------------------------------ render
def snoozed():
    s = rj(SNOOZE_F, {}) or {}
    return s if (ts(s.get("until")) or 0) > NOW else None


def idle_txt(i):
    return f"{i['worker']} idle {ago(i['since'])} ({i['why']}) fits {i['n']}: {' '.join(i['rows'])}"


def line(r):
    if r["level"] == 0 and not r["aging_wait"]:
        return ""
    tag = {0: "AGING", 1: "CAPACITY", 2: "CAPACITY WARN", 3: "CAPACITY ALARM"}[r["level"]]
    p = r["pace"]
    parts = [idle_txt(i) for i in sorted(r["idle"], key=lambda i: -i.get("level", 0))]
    if r["unsent"]:
        parts.append("assigned to remote-claude but never mailed: " + " ".join(r["unsent"][:4]))
    if r["aging_ready"]:
        parts.append(f"READY P0/P1 aging {len(r['aging_ready'])}: " + " ".join(f"{a}({ago(NOW - s)})" for a, _, s in r["aging_ready"][:3]))
    if r["aging_wait"]:
        parts.append(f"waiting on Owner > 24 h {len(r['aging_wait'])}: " + " ".join(f"{a}({ago(NOW - s)})" for a, s in r["aging_wait"][:3])
                     + " -> apply default or state why not")
    pace = f"coordinator week {p.get('week')}% {p.get('word')} pace" + (f", allowance {p['allowance']}%/day" if p.get("allowance") is not None else "")
    act = " -> DISPATCH before ending the turn (capacity.py brief)" if r["idle"] else ""
    return f"{tag}: " + " | ".join(parts) + f" [{pace}]{act}"


def brief(r):
    out = [line(r) or "CAPACITY: nothing idle with fitting READY rows."]
    for i in r["idle"]:
        out.append(f"  {i['worker']}: {HOW.get(i['worker'], '')}")
    out.append("  workers: " + "; ".join(f"{k}: {v}" for k, v in r["workers"].items()))
    if r["close_rows"]:
        out.append("  bare job-name READY rows (close or merge): " + " ".join(r["close_rows"][:6]))
    if r["job_rows"]:
        out.append("  token-free (job runner, CPU only): " + " ".join(r["job_rows"]))
    s = snoozed()
    if s:
        out.append(f"  stop-guard snoozed until {s['until']}: {s.get('why', '')}")
    return "\n".join(out[:8])


def stop_check(stop_input):
    if disabled(stop=True):
        return ""
    try:
        ev_ = json.loads(stop_input or "{}")
        if ev_.get("stop_hook_active"):
            return ""
        tp = str(ev_.get("transcript_path") or "")
        if tp and PROJECT_KEY not in tp:      # only coordinator's own project sessions, never other projects/headless
            return ""
    except Exception:
        pass
    r = result()
    if r["level"] < 3 or not any(i.get("level", 0) >= 3 for i in r["idle"]) or snoozed():
        return ""
    st = rj(STATE_F, {}) or {}
    sig = " ".join(sorted(f"{i['worker']}@{int(i['since'])}" for i in r["idle"] if i.get("level", 0) >= 3))
    n = int(st.get("block_n", 0)) if st.get("block_sig") == sig else 0
    every = min(STOP_EVERY * 2 ** max(n - 1, 0), 4 * 3600)    # same idle episode blocked again: 45, 90, 180, 240 min (token cost cap)
    if NOW - (ts(st.get("last_block")) or 0) < every:
        return ""
    st.update(last_block=utc(NOW), block_sig=sig, block_n=n + 1)
    wj(STATE_F, st)
    ev("BLOCK", line(r)[:300])
    return (line(r) + "\nDispatch one fitting row now (one call: " +
            "; ".join(f"{i['worker']}: {HOW.get(i['worker'], '')}" for i in r["idle"] if i.get("level", 0) >= 3)[:400] +
            "), or if there is a real reason not to: python3 " + os.path.join(D, "capacity.py") +
            " snooze <hours> '<reason>' (logged). Repeat blocks for the same idle episode back off 45/90/180/240 min.")


def ev(kind, text):
    try:
        with open(EVENTS_F, "a") as f:
            f.write(f"{utc(NOW)}\t{kind}\t{' '.join(str(text).split())}\n")
    except Exception:
        pass


def main():
    a = sys.argv[1:] or ["line"]
    if a[0] == "snooze":
        h = min(max(float(a[1]) if len(a) > 1 else 1, 0.1), 8)
        why = " ".join(a[2:]).strip()
        if not why:
            print("snooze needs a reason: capacity.py snooze <hours> '<reason>'"); return 2
        wj(SNOOZE_F, dict(until=utc(NOW + h * 3600), why=why, at=utc(NOW)))
        ev("SNOOZE", f"{h}h {why}")
        print(f"capacity stop-guard snoozed until {utc(NOW + h * 3600)} ({why})"); return 0
    if a[0] == "unsnooze":
        try:
            os.remove(SNOOZE_F)
        except OSError:
            pass
        ev("UNSNOOZE", ""); return 0
    if disabled():
        return 0
    if a[0] == "stop":
        msg = stop_check(os.environ.get("STOP_INPUT") or (sys.stdin.read() if not sys.stdin.isatty() else ""))
        if msg:
            print(msg)
            return 2
        return 0
    r = result(fresh="--fresh" in a)
    if a[0] == "json":
        print(json.dumps(r, indent=1))
    elif a[0] == "brief":
        print(brief(r))
    elif a[0] == "line":
        min_lv = int(a[a.index("--min") + 1]) if "--min" in a else 1
        if r["level"] >= min_lv:
            l = line(r)
            mx = int(a[a.index("--max") + 1]) if "--max" in a else 0
            if l:
                print(l if not mx or len(l) <= mx else l[: mx - 1] + "…")
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    except Exception:
        rc = 0
    sys.exit(rc if rc in (0, 2) else 0)
