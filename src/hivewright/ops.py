#!/usr/bin/env python3
"""ops.py - the state store and SOURCE OF TRUTH for coordinator's work board (Owner 2026-11-30 18:05).

State is plain TSV in ops_state/ (override with env OPS_STATE): tasks.tsv, waiting.tsv, decisions.tsv, log.tsv,
events.tsv, header.md (the board's fixed lead lines). TODO/coordinator.md is GENERATED from it (every write
re-renders it); never edit the board by hand. The TODO doc's work-item, per-agent, waiting and decision tables are
generated from the same files (todo_doc/ops_feed.py, run by collect.py).

One-line verbs (use these):
  ops.py add-task "title" [-p P1] [-a agent] [--id ID] [--path P] [--next N] [--status ready|running|...]
                  [--ref job:<job id>|agent:<sub-agent id>|ct:<name>]   (reconcile.py closes the row when that ends)
  ops.py start|park|block ID [note]        ops.py done ID [note]   (ID = task, or wN = answer a waiting item)
  ops.py wait "question for Owner" [--task ID] [--on a peer]     (with --task the task becomes 'waiting')
  ops.py decide "text" [--by owner] [--ref path] [--at HH:MM]    (dated decision log)
  ops.py log "text" [--task ID] [--by X] [--at HH:MM]            (day log; replaces the board's LOG lines)
  ops.py assign AGENT ID [ID ...]                                 (owner column = assignment)
  ops.py next | list [--status S] [--all] | show ID | log --list [-n 20] [--today] | decisions [-n 20]
  ops.py render [--out FILE] [--short]     board markdown to stdout (or FILE); --short = 40-line view
  ops.py board                              re-render TODO/coordinator.md (done automatically after writes)
Older forms still work: task add|start|done|wait|park|block|set|show, wait add|done|list, import-board.
Board guard: if the board file was edited by hand since the last render, the edit is saved to
<board>.handedit_<UTC> before it is overwritten, and a WARNING is printed (fold it in with the verbs above).
Env: OPS_STATE (state dir), OPS_BOARD (board file; default TODO/coordinator.md, or $OPS_STATE/board.md when
OPS_STATE is set), OPS_NO_RENDER=1 (skip the automatic board render).
"""
import argparse, contextlib, fcntl, hashlib, os, re, shutil, sys
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from dataclasses import dataclass, fields, asdict
from datetime import datetime, timezone, timedelta

D = os.path.dirname(os.path.abspath(__file__))
HAND_BOARD = os.path.join(C.INSTANCE, "TODO", C.COORDINATOR + ".md")
BOARD = HAND_BOARD                         # kept for import-board's default
STATUSES = ("running", "ready", "waiting", "blocked", "parked", "done")
PRIOS = ("P0", "P1", "P2", "P3")
ME = C.COORDINATOR


def sdir():
    return os.environ.get("OPS_STATE") or C.OPS_DIR


def board_path():
    if os.environ.get("OPS_BOARD"):
        return os.environ["OPS_BOARD"]
    return os.path.join(os.environ["OPS_STATE"], "board.md") if os.environ.get("OPS_STATE") else HAND_BOARD


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def at_time(s):
    """'HH:MM' (today, UTC) or ISO -> ISO Z string; '' -> now."""
    if not s:
        return now()
    if re.match(r"^\d\d:\d\d$", s):
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT") + s + ":00Z"
    s = s.replace(" ", "T")
    return s if s.endswith("Z") else (s + ":00Z" if len(s) == 16 else s + "Z")


def clean(s):
    return " ".join(str(s if s is not None else "").replace("\t", " ").split())


@dataclass
class Task:
    id: str
    status: str = "ready"
    priority: str = "P2"
    owner: str = ME
    title: str = ""
    path: str = ""
    next: str = ""
    on_finish: str = ""
    budget_ktok: str = ""
    created: str = ""
    updated: str = ""
    ref: str = ""          # link for reconcile.py: job:<job id> | agent:<sub-agent id> | ct:<claude_task name> (comma list)


@dataclass
class Wait:
    id: str
    since: str = ""
    item: str = ""
    status: str = "open"
    done_at: str = ""
    on: str = C.OWNER_NAME
    task: str = ""
    note: str = ""


@dataclass
class Decision:
    utc: str
    by: str = ""
    text: str = ""
    ref: str = ""


@dataclass
class Log:
    utc: str
    by: str = ""
    task: str = ""
    text: str = ""


@dataclass
class Event:
    utc: str
    task: str = ""
    event: str = ""
    note: str = ""


TABLES = {"tasks": Task, "waiting": Wait, "decisions": Decision, "log": Log, "events": Event}


def path(name):
    return os.path.join(sdir(), f"{name}.tsv")


def load(name):
    cls = TABLES[name]
    flds = fields(cls)
    out = []
    try:
        with open(path(name), encoding="utf8") as fh:
            head = fh.readline().rstrip("\n").split("\t")
            for line in fh:
                line = line.rstrip("\n")
                if not line:
                    continue
                v = dict(zip(head, line.split("\t")))
                # a column missing from an older file gets the field default (e.g. Wait.on = Owner)
                out.append(cls(**{f.name: v[f.name] if f.name in v else
                                  (f.default if isinstance(f.default, str) else "") for f in flds}))
    except FileNotFoundError:
        pass
    return out


def save(name, rows):
    cls = TABLES[name]
    cols = [f.name for f in fields(cls)]
    os.makedirs(sdir(), exist_ok=True)
    p = path(name)
    tmp = f"{p}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf8") as fh:
        fh.write("\t".join(cols) + "\n")
        for r in rows:
            d = asdict(r)
            fh.write("\t".join(clean(d[c]) for c in cols) + "\n")
    os.replace(tmp, p)


def append(name, row):
    """append one row; a file with an older header is rewritten with the current columns first."""
    p = path(name)
    cols = [f.name for f in fields(TABLES[name])]
    if os.path.exists(p):
        with open(p, encoding="utf8") as fh:
            head = fh.readline().rstrip("\n").split("\t")
        if head != cols:
            save(name, load(name))
    new = not os.path.exists(p)
    with open(p, "a", encoding="utf8") as fh:
        if new:
            fh.write("\t".join(cols) + "\n")
        fh.write("\t".join(clean(v) for v in asdict(row).values()) + "\n")


@contextlib.contextmanager
def locked():
    os.makedirs(sdir(), exist_ok=True)
    with open(os.path.join(sdir(), ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def event(task, ev, note=""):
    append("events", Event(now(), task, ev, note))


def get(tasks, tid):
    for t in tasks:
        if t.id == tid:
            return t
    sys.exit(f"no task {tid} (ops.py list --all)")


def check_id(tid):
    if not re.match(r"^[A-Za-z0-9][\w.-]{0,47}$", tid):
        sys.exit("task id: letters, digits, '_', '-', '.' (max 48)")


def new_task_id(tasks):
    stamp = datetime.now(timezone.utc).strftime("t%m%d-")
    n = 1 + max([int(t.id[len(stamp):]) for t in tasks if t.id.startswith(stamp) and t.id[len(stamp):].isdigit()] or [0])
    return f"{stamp}{n}"


def new_wait_id(ws):
    return "w%d" % (1 + max([int(w.id[1:]) for w in ws if re.match(r"^w\d+$", w.id)] or [0]))


# ------------------------------------------------------------------------------------------------ task verbs
def add_task(tasks, tid, title, priority="P2", owner=ME, status="ready", path_="", next_="", on_finish="",
             budget_ktok="", created="", ref=""):
    check_id(tid)
    if any(t.id == tid for t in tasks):
        sys.exit(f"task {tid} exists (use ops.py task set)")
    if priority not in PRIOS or status not in STATUSES:
        sys.exit(f"priority in {PRIOS}, status in {STATUSES}")
    c = created or now()
    t = Task(tid, status, priority, owner or ME, title, path_, next_, on_finish, budget_ktok, c, c, ref)
    tasks.append(t)
    return t


def set_status(t, verb, note=""):
    t.status = {"start": "running", "done": "done", "park": "parked", "block": "blocked", "ready": "ready"}[verb]
    if note:
        t.next = note
    t.updated = now()


def task_cmd(a):
    with locked():
        tasks = load("tasks")
        if a.verb == "add":
            t = add_task(tasks, a.id, a.title, a.priority, a.owner, a.status, a.path, a.next, a.on_finish, a.budget_ktok)
            save("tasks", tasks); event(a.id, "add", a.title)
            print(f"added {a.id} [{t.status} {t.priority}] {clean(t.title)[:80]}")
            return
        t = get(tasks, a.id)
        if a.verb == "show":
            for k, v in asdict(t).items():
                print(f"{k}: {v}")
            return
        if a.verb == "set":
            names = {f.name for f in fields(Task)} - {"id", "created", "updated"}
            for kv in a.kv:
                k, _, v = kv.partition("=")
                if k not in names:
                    sys.exit(f"unknown field {k} (one of {sorted(names)})")
                if k == "status" and v not in STATUSES or k == "priority" and v not in PRIOS:
                    sys.exit(f"bad {k}: {v}")
                setattr(t, k, v)
            t.updated = now()
            ev, note = "set", " ".join(a.kv)
        elif a.verb == "wait":
            t.status, t.next, t.updated, ev, note = "waiting", a.on, now(), "wait", a.on
        else:
            set_status(t, a.verb, a.note)
            ev, note = a.verb, a.note or ""
        save("tasks", tasks); event(t.id, ev, note)
        print(f"{t.id} -> {t.status}" + (f" | on finish: {t.on_finish}" if a.verb == "done" and t.on_finish else ""))


def add_task_cmd(a):
    with locked():
        tasks = load("tasks")
        tid = a.id or new_task_id(tasks)
        t = add_task(tasks, tid, " ".join(a.title), a.priority, a.agent, a.status, a.path, a.next, a.on_finish,
                     ref=a.ref)
        save("tasks", tasks); event(tid, "add", t.title)
    print(f"added {tid} [{t.status} {t.priority} {t.owner}] {clean(t.title)[:80]}")


def short_status_cmd(a):
    """start|park|block|done ID [note]; done wN answers a waiting item."""
    note = " ".join(a.note)
    with locked():
        if a.cmd == "done" and re.match(r"^w\d+$", a.id):
            ws = load("waiting")
            w = next((x for x in ws if x.id == a.id), None)
            if not w:
                sys.exit(f"no waiting item {a.id}")
            w.status, w.done_at, w.note = "done", now()[:16], note or w.note
            save("waiting", ws); event(w.id, "wait-done", note or w.item)
            print(f"{w.id} answered" + (f": {note[:80]}" if note else ""))
            return
        tasks = load("tasks")
        t = get(tasks, a.id)
        set_status(t, a.cmd, note)
        save("tasks", tasks); event(t.id, a.cmd, note)
    print(f"{t.id} -> {t.status}" + (f" | on finish: {t.on_finish}" if a.cmd == "done" and t.on_finish else ""))


def assign_cmd(a):
    with locked():
        tasks = load("tasks")
        for tid in a.ids:
            t = get(tasks, tid)
            t.owner, t.updated = a.agent, now()
            event(tid, "assign", a.agent)
        save("tasks", tasks)
    print(f"assigned {', '.join(a.ids)} -> {a.agent}")


def order(ts):
    rank = {"running": 0, "ready": 1, "waiting": 2, "blocked": 3, "parked": 4, "done": 5}
    return sorted(ts, key=lambda t: (rank.get(t.status, 9), t.priority or "P9", t.created, t.id))


def fmt(t, w=110, owner=False):
    tag = f"[{t.status} {t.priority}" + (f" {t.owner}" if owner and t.owner and t.owner != ME else "") + "]"
    s = f"{t.id} {tag} {t.title}" + (f" | next: {t.next}" if t.next else "") + (f" | {t.path}" if t.path else "")
    return s if len(s) <= w else s[: w - 1] + "…"


def list_cmd(a):
    ts = load("tasks")
    if a.status:
        ts = [t for t in ts if t.status == a.status]
    elif not a.all:
        ts = [t for t in ts if t.status != "done"]
    for t in order(ts):
        print(fmt(t, 160, owner=True))
    if not ts:
        print("(no tasks)")


def show_cmd(a):
    for name in ("tasks", "waiting"):
        for r in load(name):
            if r.id == a.id:
                for k, v in asdict(r).items():
                    print(f"{k}: {v}")
                return
    sys.exit(f"no task or waiting item {a.id}")


def next_cmd(a):
    ts = [t for t in order(load("tasks")) if t.status in ("running", "ready")]
    for t in ts[: a.n]:
        print(fmt(t, owner=True))
    if not ts:
        print("(nothing ready)")


# ------------------------------------------------------------------------------------------------ waiting, decisions, log
def add_wait(ws, item, on=None, task="", since=""):
    w = Wait(new_wait_id(ws), (since or now())[:16], item, "open", "", on or C.OWNER_NAME, task, "")
    ws.append(w)
    return w


def wait_cmd(a):
    args = a.args
    legacy = bool(args) and args[0] in ("add", "done", "list")
    verb = args[0] if legacy else ("add" if args else "list")
    rest = args[1:] if legacy else args
    if verb in ("add", "done") and not rest:
        sys.exit("ops.py wait \"question\" [--task ID] | wait done wN | wait list")
    with locked():
        ws = load("waiting")
        if verb == "add":
            w = add_wait(ws, " ".join(rest), a.on, a.task or "")
            if a.task:
                tasks = load("tasks")
                t = get(tasks, a.task)
                t.status, t.next, t.updated = "waiting", f"{w.id}: {w.item}", now()
                save("tasks", tasks); event(t.id, "wait", w.id)
            save("waiting", ws); event(w.id, "wait-add", w.item)
            print(f"{w.id} added (waiting on {w.on})")
        elif verb == "done":
            for wid in rest:
                w = next((x for x in ws if x.id == wid), None)
                if not w:
                    sys.exit(f"no waiting item {wid}")
                w.status, w.done_at = "done", now()[:16]
                event(w.id, "wait-done", w.item)
            save("waiting", ws); print("done:", " ".join(rest))
        else:
            for w in ws:
                if w.status == "open":
                    print(f"{w.id} (since {w.since[:16]}, on {w.on}) {w.item}")


def decide_cmd(a):
    with locked():
        d = Decision(at_time(a.at)[:16], a.by, a.text, a.ref)
        append("decisions", d); event("-", "decide", a.text)
    print(f"decision logged {d.utc}")


def decisions_cmd(a):
    for d in sorted(load("decisions"), key=lambda d: d.utc, reverse=True)[: a.n]:
        print(f"{d.utc} {d.by}: {d.text}" + (f" [{d.ref}]" if d.ref else ""))


def log_cmd(a):
    if a.list or not a.text:
        rows = sorted(load("log"), key=lambda r: r.utc, reverse=True)
        if a.today:
            day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            rows = [r for r in rows if r.utc.startswith(day)]
        for r in rows[: a.n]:
            print(f"({r.utc[11:16]} {r.utc[:10]}) " + (f"[{r.task}] " if r.task else "") + r.text)
        return
    with locked():
        r = Log(at_time(a.at)[:16], a.by, a.task or "", " ".join(a.text))
        append("log", r)
    print(f"logged {r.utc}")


# ------------------------------------------------------------------------------------------------ rendering
HEADER_DEFAULT = ("Loop: `agent_sync/tick.py` -> act -> `ops.py` verbs (add-task [--ref job:ID|agent:ID], start, done, "
                  "wait, decide, log, assign; `ops.py -h`). `reconcile.py` closes rows whose job or sub-agent ended.")


def hm(utc):
    """ISO -> '(HH:MM D Mon)' (the stamp handoff.py parses)."""
    try:
        d = datetime.strptime(utc[:16], "%Y-%m-%dT%H:%M")
        return f"({d:%H:%M} {d.day} {d:%b})"
    except ValueError:
        return f"({utc})"


def render(max_lines=40, now_dt=None):
    """short view (<= max_lines lines): ops.py render --short."""
    now_dt = now_dt or datetime.now(timezone.utc)
    ts, ws, ds = order(load("tasks")), load("waiting"), load("decisions")
    cut24 = (now_dt - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    run = [t for t in ts if t.status == "running"]
    ready = [t for t in ts if t.status == "ready"]
    wt = [t for t in ts if t.status in ("waiting", "blocked")]
    done = sorted([t for t in ts if t.status == "done" and t.updated >= cut24], key=lambda t: t.updated, reverse=True)
    wopen = [w for w in ws if w.status == "open"]
    head = [f"# {C.COORDINATOR} board (RENDERED by ops.py {now_dt:%Y-%m-%d %H:%M} UTC; do not edit: use ops.py)", ""]
    secs = [("RUNNING", [fmt(t) for t in run]),
            (f"WAITING ON {C.OWNER_NAME.upper()}", [(f"{w.id} {w.item}"[:96] + f" (since {w.since[5:10]})") for w in wopen]),
            ("READY (priority order)", [fmt(t) for t in ready]),
            ("WAITING / BLOCKED tasks", [fmt(t) for t in wt]),
            ("DONE 24h", [f"{t.id} {t.updated[11:16]} {t.title}"[:110] for t in done]),
            ("DECISIONS (last 3)", [f"{d.utc} {d.by}: {d.text}"[:110] for d in sorted(ds, key=lambda d: d.utc)[-3:]])]
    budget = max_lines - len(head) - 2 * len(secs)
    caps = {"RUNNING": 8, f"WAITING ON {C.OWNER_NAME.upper()}": 8, "READY (priority order)": 10, "WAITING / BLOCKED tasks": 4,
            "DONE 24h": 5, "DECISIONS (last 3)": 3}
    out = list(head)
    for name, rows in secs:
        cap = min(caps[name], max(budget, 0))
        shown = rows[:cap]
        budget -= len(shown)
        out.append(f"## {name} ({len(rows)})")
        out += [f"- {r}" for r in shown] + ([f"- … +{len(rows) - len(shown)} more (ops.py list)"] if len(rows) > len(shown) else [])
        out.append("")
    return "\n".join(out[:max_lines]).rstrip() + "\n"


def md_row(cells):
    return "| " + " | ".join(str(x).replace("|", "/") for x in cells) + " |"


def render_board(now_dt=None, width=160, log_n=12, done_n=12, dec_n=12, ans_n=5):
    """the full work board (TODO/coordinator.md), 2026-12-01 layout: a count table, then the three sections other
    tools parse as '## NAME (n)' + '- item' lines (RUNNING, WAITING ON OWNER, READY: ops_digest.py, tick.py fallback,
    hivemind), then history as tables (DONE / ANSWERED / DECISIONS / LOG, 24 h, capped; full history: ops.py list,
    decisions, log --list)."""
    now_dt = now_dt or datetime.now(timezone.utc)
    cut24 = (now_dt - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
    ts, ws = order(load("tasks")), load("waiting")
    ds = sorted(load("decisions"), key=lambda d: d.utc, reverse=True)
    lg = sorted(load("log"), key=lambda r: r.utc, reverse=True)
    c = lambda s, w=width: s if len(s) <= w else s[: w - 1] + "…"
    hp = os.path.join(sdir(), "header.md")
    header = open(hp, encoding="utf8").read().strip() if os.path.exists(hp) else HEADER_DEFAULT
    run = [t for t in ts if t.status == "running"]
    ready = [t for t in ts if t.status == "ready"]
    other = [t for t in ts if t.status in ("waiting", "blocked", "parked")]
    wopen = [w for w in ws if w.status == "open"]
    done = sorted([t for t in ts if t.status == "done" and t.updated[:16] >= cut24], key=lambda t: t.updated, reverse=True)
    out = [f"# {C.COORDINATOR} work board (GENERATED by ops.py {now_dt:%Y-%m-%d %H:%M} UTC; edit via ops.py, never by hand)",
           "", md_row(["Running", f"Waiting on {C.OWNER_NAME}", "Ready", "Waiting / blocked / parked", "Done 24 h"]),
           md_row(["---"] * 5), md_row([len(run), len(wopen), len(ready), len(other), len(done)]), "", header, ""]

    def sec(name, rows, total=None):
        out.append(f"## {name} ({len(rows) if total is None else total})")
        out.extend(f"- {r}" for r in rows)
        out.append("")

    def table(name, head, rows, total, more):
        out.append(f"## {name} ({total})")
        if rows:
            out.extend([md_row(head), md_row(["---"] * len(head))] + [md_row(r) for r in rows])
        if total > len(rows):
            out.append(f"+{total - len(rows)} more: {more}")
        out.append("")

    sec("RUNNING", [c(fmt(t, 10**6, owner=True)) for t in run])
    sec(f"WAITING ON {C.OWNER_NAME.upper()}", [(f"{w.id} " + (f"[on {w.on}] " if w.on and w.on.lower() not in C.OWNER_ALIASES else "") + " ".join(w.item.split())
                               + (f" (task {w.task})" if w.task else "") + f" (since {w.since[5:10]})") for w in wopen])
    sec("READY / TODO (priority order)", [c(fmt(t, 10**6, owner=True)) for t in ready])
    sec("OTHER: waiting on others, blocked, parked", [c(fmt(t, 10**6, owner=True)) for t in other])
    table("DONE 24h", ["UTC", "ID", "Result"],
          [[t.updated[11:16], t.id, c(t.next or t.title, 110)] for t in done[:done_n]], len(done), "ops.py list --status done")
    wd = sorted([w for w in ws if w.status == "done" and w.done_at >= cut24], key=lambda w: w.done_at, reverse=True)
    if wd:
        table("ANSWERED 24h (waiting items)", ["UTC", "ID", "Answer"],
              [[w.done_at[11:16], w.id, c(w.note or "answered", 110)] for w in wd[:ans_n]], len(wd), "ops.py show wN")
    d24 = [d for d in ds if d.utc >= cut24]
    table("DECISIONS 24h (newest first)", ["When", "By", "Decision"],
          [[hm(d.utc), C.OWNER_NAME if d.by.lower() in C.OWNER_ALIASES else d.by, c(d.text, 130)] for d in d24[:dec_n]],
          len(d24), "ops.py decisions -n 50")
    l24 = [r for r in lg if r.utc >= cut24]
    table("LOG 24h (newest first)", ["When", "Task", "Entry"],
          [[hm(r.utc), r.task or "-", c(r.text, 130)] for r in l24[:log_n]], len(l24), "ops.py log --list -n 100")
    return "\n".join(out).rstrip() + "\n"


def sha(txt):
    return hashlib.sha256(txt.encode()).hexdigest()


def write_board(out=None, quiet=False):
    """render the full board into the board file; a hand edit since the last render is saved, never lost."""
    out = out or board_path()
    txt = render_board()
    shaf = os.path.join(sdir(), "board.sha")
    last = open(shaf).read().split() if os.path.exists(shaf) else []
    if os.path.exists(out):
        cur = open(out, encoding="utf8", errors="replace").read()
        known = last[1:2] == [os.path.abspath(out)]
        if (known and sha(cur) != last[0]) or (not known and cur.strip() and "(GENERATED by ops.py" not in cur[:200]):
            keep = f"{out}.handedit_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}"
            shutil.copy2(out, keep)
            print(f"WARNING board was edited by hand since the last render; saved to {keep}. "
                  "Fold the change in with ops.py verbs (the board is generated).", file=sys.stderr)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    tmp = f"{out}.tmp{os.getpid()}"
    open(tmp, "w", encoding="utf8").write(txt)
    os.replace(tmp, out)
    open(shaf, "w").write(f"{sha(txt)} {os.path.abspath(out)}\n")
    if not quiet:
        print(f"board {out} ({txt.count(chr(10))} lines, {len(txt.encode())} B)")
    return out


def auto_board():
    if os.environ.get("OPS_NO_RENDER") == "1":
        return
    try:
        with locked():
            write_board(quiet=True)
    except Exception as e:                       # the store write already succeeded; never fail a verb on the view
        print(f"(board render failed: {e})", file=sys.stderr)


def render_cmd(a):
    txt = render(a.max_lines) if a.short else render_board()
    if not a.out:
        sys.stdout.write(txt)
        return
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    tmp = a.out + ".tmp"
    open(tmp, "w", encoding="utf8").write(txt)
    os.replace(tmp, a.out)
    print(f"rendered {a.out} ({txt.count(chr(10))} lines, {len(txt.encode())} B)")


def board_cmd(a):
    with locked():
        write_board(a.out)


# ------------------------------------------------------------------------------------------------ views for the TODO doc
def doc_rows(now_dt=None, width=150):
    """-> dict of row lists (plain text, header row first) for todo_doc/ops_feed.py."""
    now_dt = now_dt or datetime.now(timezone.utc)
    cut24 = (now_dt - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M")
    cut7d = (now_dt - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")
    c = lambda s: (s if len(s) <= width else s[: width - 1] + "…") if s else "-"
    ts, ws = order(load("tasks")), load("waiting")
    open_ts = [t for t in ts if t.status != "done"]
    done24 = [t for t in ts if t.status == "done" and t.updated[:16] >= cut24]
    tasks = [["ID", "Agent", "Priority", "Status", "Task", "Next / note", "Updated (UTC)"]]
    for t in open_ts:
        tasks.append([t.id, t.owner or ME, t.priority, t.status, c(t.title), c(t.next), t.updated[5:16].replace("T", " ")])
    agents = {}
    for t in open_ts + done24:
        a = agents.setdefault(t.owner or ME, {"running": [], "ready": [], "other": [], "done": []})
        a["done" if t.status == "done" else t.status if t.status in ("running", "ready") else "other"].append(t)
    ag = [["Agent", "Running", "Ready", "Waiting / blocked / parked", "Done 24h", "Running now"]]
    for name in sorted(agents, key=lambda n: (n != ME, n)):
        a = agents[name]
        ag.append([name, str(len(a["running"])), str(len(a["ready"])), str(len(a["other"])), str(len(a["done"])),
                   c("; ".join(t.id for t in a["running"])) if a["running"] else "-"])
    wt = [["ID", "Since (UTC)", "Waiting on", "Question", "Status"]]
    for w in [w for w in ws if w.status == "open"] + sorted([w for w in ws if w.status == "done" and w.done_at >= cut24],
                                                           key=lambda w: w.done_at, reverse=True):
        st = "open" if w.status == "open" else f"answered {w.done_at[11:16]}" + (f": {w.note}" if w.note else "")
        wt.append([w.id, w.since[5:16].replace("T", " "), w.on or C.OWNER_NAME, " ".join(w.item.split()) or "-", c(st)])
    dec = [["When (UTC)", "By", "Decision"]]
    for d in sorted([d for d in load("decisions") if d.utc >= cut7d], key=lambda d: d.utc, reverse=True):
        dec.append([d.utc[5:16].replace("T", " "), d.by or "-", c(d.text)])
    counts = {s: sum(1 for t in ts if t.status == s) for s in STATUSES}
    counts["waiting_items"] = sum(1 for w in ws if w.status == "open")
    counts["done24"] = len(done24)
    return {"tasks": tasks, "agents": ag, "waiting": wt, "decisions": dec, "counts": counts}


# ------------------------------------------------------------------------------------------------ import (seed) from a hand board
def parse_board(text):
    secs, cur = {}, None
    for l in text.splitlines():
        if l.startswith("## "):
            cur = l[3:].strip().upper(); secs[cur] = []
        elif cur and re.match(r"^(- |\d+\. )", l):
            secs[cur].append(re.sub(r"^(- |\d+\. )", "", l.strip()))
    pick = lambda p: next((v for k, v in secs.items() if k.startswith(p)), [])
    return pick("RUNNING"), pick("WAITING"), pick("READY")


def import_cmd(a):
    run, wait, ready = parse_board(open(a.board, encoding="utf8", errors="replace").read())
    with locked():
        ts, ws = load("tasks"), load("waiting")
        titles = {clean(t.title) for t in ts}
        witems = {clean(w.item) for w in ws}
        stamp = datetime.now(timezone.utc).strftime("%m%d")
        add_t, add_w = [], []
        for kind, items in (("running", run), ("ready", ready)):
            for i, it in enumerate(items, 1):
                if clean(it) in titles or clean(re.sub(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,47}:\s+", "", it)) in titles:
                    continue
                m = re.match(r"^([A-Za-z0-9][A-Za-z0-9_.-]{2,47}):\s+(.*)$", it)
                jobid = m and kind == "running" and "-" in m.group(1)
                tid = m.group(1) if jobid else f"{'run' if kind == 'running' else 'r'}{stamp}-{i}"
                title = m.group(2) if jobid else it
                while any(t.id == tid for t in ts + add_t):
                    tid += "b"
                prio = "P1" if kind == "running" or i <= 2 else "P2"
                add_t.append(Task(tid, kind, prio, ME, title, "", "", "", "", now(), now()))
        n = 1 + max([int(w.id[1:]) for w in ws if re.match(r"^w\d+$", w.id)] or [0])
        for it in wait:
            if clean(it) in witems or it.lower().startswith("parked"):
                continue
            add_w.append(Wait(f"w{n}", now()[:16], it)); n += 1
        print(f"import from {a.board}: {len(add_t)} tasks, {len(add_w)} waiting items"
              + (" (dry run, nothing written)" if a.dry_run else ""))
        for t in add_t:
            print("  +", fmt(t, 100))
        for w in add_w:
            print("  +", w.id, w.item[:90])
        if not a.dry_run and (add_t or add_w):
            save("tasks", ts + add_t); save("waiting", ws + add_w)
            event("-", "import", f"{len(add_t)} tasks {len(add_w)} waiting from {a.board}")


# ------------------------------------------------------------------------------------------------ CLI
WRITES = {"task", "add-task", "start", "park", "block", "done", "assign", "wait", "decide", "log", "import-board"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    t = sp.add_parser("task")
    tv = t.add_subparsers(dest="verb", required=True)
    x = tv.add_parser("add"); x.add_argument("id"); x.add_argument("--title", required=True)
    x.add_argument("--priority", default="P2"); x.add_argument("--owner", default=ME)
    x.add_argument("--path", default=""); x.add_argument("--next", default=""); x.add_argument("--on-finish", default="")
    x.add_argument("--budget-ktok", default=""); x.add_argument("--status", default="ready")
    for v in ("start", "done", "park", "block"):
        y = tv.add_parser(v); y.add_argument("id"); y.add_argument("--note", default="")
    y = tv.add_parser("wait"); y.add_argument("id"); y.add_argument("--on", required=True)
    y = tv.add_parser("set"); y.add_argument("id"); y.add_argument("kv", nargs="+")
    y = tv.add_parser("show"); y.add_argument("id")
    x = sp.add_parser("add-task"); x.add_argument("title", nargs="+"); x.add_argument("--id", default="")
    x.add_argument("-p", "--priority", default="P2", choices=PRIOS); x.add_argument("-a", "--agent", default=ME)
    x.add_argument("--path", default=""); x.add_argument("--next", default=""); x.add_argument("--on-finish", default="")
    x.add_argument("--status", default="ready", choices=STATUSES)
    x.add_argument("--ref", default="", help="job:<id> | agent:<sub-agent id> | ct:<name>: lets reconcile.py close the row")
    for v in ("start", "park", "block", "done"):
        y = sp.add_parser(v); y.add_argument("id"); y.add_argument("note", nargs="*")
    y = sp.add_parser("assign"); y.add_argument("agent"); y.add_argument("ids", nargs="+")
    y = sp.add_parser("show"); y.add_argument("id")
    n = sp.add_parser("next"); n.add_argument("-n", type=int, default=5)
    l = sp.add_parser("list"); l.add_argument("--status", choices=STATUSES); l.add_argument("--all", action="store_true")
    w = sp.add_parser("wait"); w.add_argument("args", nargs="*"); w.add_argument("--task", default="")
    w.add_argument("--on", default=C.OWNER_NAME)
    dc = sp.add_parser("decide"); dc.add_argument("text"); dc.add_argument("--by", default=C.OWNER)
    dc.add_argument("--ref", default=""); dc.add_argument("--at", default="")
    y = sp.add_parser("decisions"); y.add_argument("-n", type=int, default=20)
    lg = sp.add_parser("log"); lg.add_argument("text", nargs="*"); lg.add_argument("--task", default="")
    lg.add_argument("--by", default=ME); lg.add_argument("--at", default=""); lg.add_argument("--list", action="store_true")
    lg.add_argument("-n", type=int, default=20); lg.add_argument("--today", action="store_true")
    r = sp.add_parser("render"); r.add_argument("--out"); r.add_argument("--max-lines", type=int, default=40)
    r.add_argument("--short", action="store_true")
    b = sp.add_parser("board"); b.add_argument("--out")
    im = sp.add_parser("import-board"); im.add_argument("--board", default=BOARD); im.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    {"task": task_cmd, "add-task": add_task_cmd, "start": short_status_cmd, "park": short_status_cmd,
     "block": short_status_cmd, "done": short_status_cmd, "assign": assign_cmd, "show": show_cmd,
     "next": next_cmd, "list": list_cmd, "wait": wait_cmd, "decide": decide_cmd, "decisions": decisions_cmd,
     "log": log_cmd, "render": render_cmd, "board": board_cmd, "import-board": import_cmd}[a.cmd](a)
    readonly = (a.cmd == "task" and a.verb == "show") or (a.cmd == "wait" and (not a.args or a.args[0] == "list")) \
        or (a.cmd == "log" and (a.list or not a.text)) or (a.cmd == "import-board" and a.dry_run)
    if a.cmd in WRITES and not readonly:
        auto_board()
    return 0


if __name__ == "__main__":
    sys.exit(main())
