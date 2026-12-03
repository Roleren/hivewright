#!/usr/bin/env python3
"""progress_watch.py (coordinator 2026-11-30): token-free "is this job still progressing?" service.

the owner's rule: every job > 5 min has a cheap check that wakes its owner when a file/log/counter stops moving.
Plain Python loop (runner job `progress-watch`, nice 19, 60 s). No LLM calls, never kills or changes anything:
it reads state/jobs/*.json, job logs, /proc and stat(), and writes only under state/watches/ plus agent_sync messages.

  progress_watch.py loop [--interval 60]          the service
  progress_watch.py once [--dry-run]              one evaluation round (tests, manual)
  progress_watch.py add --job ID | --pid PID --owner ME [--expect 40m] [--file PATH@15m] [--mtime PATH@20m]
                    [--log REGEX@30m] [--counter REGEX@20m] [--cpu 20m] [--heartbeat 20m] [--out PATH]
                    [--log-path PATH] [--quiet-ok 90m --why TEXT] [--discord | --discord always] [--id ID]
  progress_watch.py list | show ID | snooze ID 60m --why TEXT | unsnooze ID | close ID | check [ID] --dry-run
"""
import argparse, datetime as dt, glob, json, os, re, shlex, statistics, subprocess, sys, threading, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, here)
import agent_sync as A   # noqa: E402

WDIR = os.path.join(A.HOME, "watches")
SDIR = os.path.join(WDIR, ".state")
CDIR = os.path.join(WDIR, "closed")
HEALTH = os.path.join(WDIR, "health.json")
STATUS = os.path.join(WDIR, "STATUS.md")
GLOBAL_STATE = os.path.join(SDIR, "_global.json")
# Owner 2026-11-30: no Discord while he is at the terminal (UserPromptSubmit hook touches this file, see IMPL.md)
TERMINAL_TS = os.environ.get("PW_TERMINAL_TS", os.path.join(A.HOME, "owner_terminal_last.ts"))
TERMINAL_QUIET = 15 * 60
TRANSCRIPT_DIRS = os.environ.get("PW_TRANSCRIPT_DIRS", os.path.join(C.CLAUDE_PROJECTS, C.PROJECT_KEY)).split(":")
SENDER = "progress-watch"
MASTER = C.COORDINATOR
REPORT_MODE_UNTIL = "2026-12-07"        # step 6: alerts of other owners' auto-watches go to MASTER only, for one week
SERVICE_IDS = ("claude-mem-guard", "host-mem-history", "discord-bridge", "codex-worker-worker", "progress-watch")
SERVICE_PREFIX = ("ops-", "presence-", "resource-", "hivemind-", "progress-watch")
MISS_SAMPLES = int(os.environ.get("PW_MISS_SAMPLES", "2"))   # consecutive missing samples before an alert
SCALE = float(os.environ.get("PW_SCALE", "1"))                # tests only: multiplies every window
REPEAT_MIN_S = float(os.environ.get("PW_REPEAT_MIN_S", "300"))  # earliest repeat of an alert
PROG = re.compile(r"\[>\]\s+(pipe_\w+)\s+(\d+)/(\d+)")      # same as jobstat.py
STAGE_LINE = re.compile(r"^\[(.)\]\s+(pipe_\w+)\s+(\d+)/(\d+) studies done(?: -- (.*))?$")
WAIT_RE = re.compile(r"waiting for available RAM|waiting on upstream|\bwaiting\b", re.I)
RECOVERY_PIPE = ("pipeline recovery: kill the WHOLE job process tree (agent_sync kill_tree / stop job), then run the "
                 "CONTINUE script; never kill a single stage worker.")
SESSION_GLOBS = (os.environ["PW_SESSION_GLOBS"].split(":") if os.environ.get("PW_SESSION_GLOBS") else
                 [os.path.expanduser(g) for g in C.PIPELINE_SESSION_GLOBS])
SYSCALLS = {"0": "read", "1": "write", "7": "poll", "23": "select", "35": "nanosleep", "61": "wait4", "202": "futex",
            "230": "clock_nanosleep", "232": "epoll_wait", "270": "pselect6", "271": "ppoll", "281": "epoll_pwait", "2": "open", "257": "openat (e.g. a FIFO nobody opens)",
            "17": "pread64", "19": "readv", "45": "recvfrom", "43": "accept", "288": "accept4"}
CLK = os.sysconf("SC_CLK_TCK")


# ---------------------------------------------------------------- small helpers
def dur(s):
    """'90s', '15m', '2h', '1d' or a bare number of minutes -> seconds."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return float(s) * 60
    m = re.fullmatch(r"\s*([\d.]+)\s*([smhd]?)\s*", str(s))
    if not m:
        raise ValueError("bad duration %r (use 90s, 15m, 2h)" % s)
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "": 60}[m[2]]


def split_at(v, default):
    """'PATH@15m' -> (PATH, 900); the suffix only counts if it parses as a duration."""
    head, sep, tail = v.rpartition("@")
    if sep:
        try:
            return head, dur(tail)
        except ValueError:
            pass
    return v, default


def fmt_age(sec):
    if sec is None or sec == float("inf"):
        return "never"
    sec = max(0, sec)
    return "%ds" % sec if sec < 90 else "%.0fm" % (sec / 60) if sec < 5400 else "%.1fh" % (sec / 3600)


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(microsecond=0).isoformat() if t else None


def ts(isos):
    try:
        return dt.datetime.fromisoformat(isos).timestamp()
    except Exception:
        return None


def tstat(path, timeout=5.0):
    """stat() with a timeout, so a hung NFS mount cannot freeze the loop. Returns os.stat_result, None (absent) or
    'TIMEOUT'."""
    box = {}

    def run():
        try:
            box["r"] = os.stat(path)
        except OSError:
            box["r"] = None
    th = threading.Thread(target=run, daemon=True); th.start(); th.join(timeout)
    return box.get("r", "TIMEOUT") if not th.is_alive() else "TIMEOUT"


def spec_path(wid):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", wid):
        sys.exit("watch ids may only use letters, digits, '_', '.', '-'")
    return os.path.join(WDIR, wid + ".json")


def specs():
    out = {}
    for f in sorted(glob.glob(os.path.join(WDIR, "*.json"))):
        if os.path.basename(f) in ("health.json",):
            continue
        s = A.read_json(f)
        if s and s.get("id"):
            out[s["id"]] = s
    return out


def wstate(wid):
    return A.read_json(os.path.join(SDIR, wid + ".json"), {}) or {}


def save_state(wid, st):
    A.write_json(os.path.join(SDIR, wid + ".json"), st)


# ---------------------------------------------------------------- /proc sampling
def proc_table():
    """One scan of /proc: pid -> dict(ppid, sid, state, ticks (utime+stime+cutime+cstime), own (utime+stime), start, comm)."""
    tab = {}
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                raw = f.read()
            comm = raw[raw.index("(") + 1:raw.rindex(")")]
            x = raw.rsplit(")", 1)[1].split()
            tab[int(d)] = dict(state=x[0], ppid=int(x[1]), sid=int(x[3]), own=int(x[11]) + int(x[12]),
                               ticks=int(x[11]) + int(x[12]) + int(x[13]) + int(x[14]), start=x[19], comm=comm)
        except (OSError, ValueError, IndexError):
            pass
    return tab


def tree(root, tab):
    """Descendants of root by ppid, plus processes in the session of any descendant (callr/fastp/STAR children
    started with setsid and reparented to init), to a fixpoint."""
    if root not in tab:
        return set()
    kids = {}
    for p, r in tab.items():
        kids.setdefault(r["ppid"], []).append(p)
    members, todo = set(), [root]
    while True:
        while todo:
            p = todo.pop()
            if p in members:
                continue
            members.add(p); todo.extend(kids.get(p, []))
        sids = {tab[p]["sid"] for p in members if p in tab and tab[p]["sid"] != tab[root]["sid"] and tab[p]["sid"] in members}
        extra = [p for p, r in tab.items() if r["sid"] in sids and p not in members]
        if not extra:
            return members
        todo = extra


def cpu_activity(members, tab, prev):
    """Per-process CPU deltas since the previous sample. prev/new: {"pid:start": ticks}. A process that is new since the
    last sample counts with its own CPU. Returns (total_ticks, new_map, per_pid_delta)."""
    new, total, per = {}, 0, {}
    for p in members:
        r = tab.get(p)
        if not r:
            continue
        k = "%d:%s" % (p, r["start"])
        new[k] = r["ticks"]
        d = r["ticks"] - prev[k] if k in prev else r["own"]
        d = max(0, d)
        per[p] = d; total += d
    return total, new, per


def blocked_on(pid):
    """'read fd 5 -> pipe:[123]' for a sleeping process (needs same uid), else its wchan."""
    try:
        with open("/proc/%d/syscall" % pid) as f:
            parts = f.read().split()
        name = SYSCALLS.get(parts[0], "syscall " + parts[0]) if parts and parts[0].lstrip("-").isdigit() else (parts[0] if parts else "?")
        if name in ("read", "write", "poll", "select") and len(parts) > 1:
            fd = int(parts[1], 16)
            try:
                return "%s fd %d -> %s" % (name, fd, os.readlink("/proc/%d/fd/%d" % (pid, fd)))
            except OSError:
                return "%s fd %d" % (name, fd)
        return name
    except (OSError, ValueError, IndexError):
        try:
            with open("/proc/%d/wchan" % pid) as f:
                return "wchan " + (f.read().strip() or "?")
        except OSError:
            return "?"


def cmdline(pid, n=90):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf8", "replace").strip()[:n]
    except OSError:
        return ""


def host_factor():
    """1.5 when the host is overloaded (MemAvailable < 80 GB or load > 2 x cores): a slow job, not a hung one."""
    try:
        mem = 0
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    mem = int(line.split()[1]) / 1024 / 1024
        load = float(open("/proc/loadavg").read().split()[0])
        return 1.5 if mem < 80 or load > 2 * (os.cpu_count() or 1) else 1.0
    except (OSError, ValueError):
        return 1.0


# ---------------------------------------------------------------- log reading
def read_log(path, st, cap=8 << 20):
    """Incremental read from the stored offset. Returns (grew, new_text)."""
    s = tstat(path) if path else None
    if s in (None, "TIMEOUT"):
        return False, ""
    off = st.get("log_off")
    if off is None or s.st_size < off:
        off = max(0, s.st_size - cap)
    if s.st_size == off:
        return False, ""
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(min(cap, s.st_size - off))
    st["log_off"] = off + len(data)
    text = data.decode("utf8", "replace")
    last = next((l.strip() for l in reversed(text.splitlines()) if l.strip()), None)
    if last:
        st["last_line"] = last[:300]
    return True, text


# ---------------------------------------------------------------- pipeline stage tracking
def pipeline_feed(pst, text, now):
    """Update per-stage (done, study, samples) triples from checklist lines; record when each last changed."""
    stages = pst.setdefault("stages", {})
    for line in text.splitlines():
        m = STAGE_LINE.match(line.strip())
        if not m:
            continue
        mark, stage, done, rest = m[1], m[2], m[3], m[5] or ""
        am = re.match(r"active:\s+(\S+)\s+\((.*)\)", rest)
        study = am[1] if am else ""
        inner = am[2] if am else rest
        sm = re.match(r"(\d+(?:/\d+)?) samples?", inner)
        triple = [done, study, sm[1] if sm else ""]
        active = mark == ">" and bool(am)
        waiting = bool(WAIT_RE.search(inner)) or not active
        s = stages.get(stage)
        if not s or s["triple"] != triple or waiting:
            stages[stage] = dict(triple=triple, since=now, active=active, waiting=waiting, line=line.strip()[:200])
        else:
            s.update(active=active, waiting=waiting, line=line.strip()[:200])


def pipeline_stalled(pst, now, window):
    return [(k, v) for k, v in sorted(pst.get("stages", {}).items())
            if v["active"] and not v["waiting"] and now - v["since"] >= window]


def find_session(job, st, log_tail_text, now):
    """Session dir of this job's pipeline: newest dir under <project>/session_logs whose checklist.txt timestamp line
    occurs in the job log tail. Cached; re-searched at most every 10 min."""
    sd = st.get("session_dir")
    if sd and os.path.isdir(sd) and now - st.get("session_checked", 0) < 600:
        return sd
    st["session_checked"] = now
    seen = set(re.findall(r"Pipeline status as of ([\d-]+ [\d:]+)", log_tail_text))
    if not seen:
        return sd
    start = ts(job.get("started") or "") or 0
    best = None
    for g in SESSION_GLOBS:
        for base in glob.glob(g):
            for d in glob.glob(os.path.join(base, "20*")):
                try:
                    t0 = dt.datetime.strptime(os.path.basename(d)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
                except ValueError:
                    continue
                if t0 < start - 300:
                    continue
                try:
                    first = open(os.path.join(d, "checklist.txt")).readline()
                except OSError:
                    continue
                m = re.search(r"Pipeline status as of ([\d-]+ [\d:]+)", first)
                if m and m[1] in seen and (best is None or t0 > best[0]):
                    best = (t0, d)
    if best:
        st["session_dir"] = best[1]
    return st.get("session_dir")


def loop_diag_silent(session_dir, stage, now, window):
    """Rule a): the stage wrote no loop_diag line for > max(3 x its median line interval, window) while other stages
    still write. Returns a text or None."""
    try:
        with open(os.path.join(session_dir, "loop_diag.log")) as f:
            lines = f.read().splitlines()
    except (OSError, TypeError):
        return None
    per = {}
    for l in lines:
        p = l.split()
        if len(p) >= 3:
            try:
                t = dt.datetime.strptime(p[0] + " " + p[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
            except ValueError:
                continue
            per.setdefault(p[2], []).append(t)
    if not per:
        return None
    ivals = {k: [b - a for a, b in zip(v, v[1:])] for k, v in per.items()}
    allv = [x for v in ivals.values() for x in v]
    med = statistics.median(ivals[stage]) if len(ivals.get(stage, [])) >= 1 else (statistics.median(allv) if allv else None)
    if med is None:
        return None
    last = max(per[stage]) if stage in per else None
    others = max((max(v) for k, v in per.items() if k != stage), default=None)
    ref = last if last is not None else min(min(v) for v in per.values())
    lim = max(3 * med, window)
    if now - ref > lim and others is not None and others > ref + med:
        return "loop_diag: %s silent %s (median interval %s, limit %s; other stages wrote %s ago)" % (
            stage, fmt_age(now - ref), fmt_age(med), fmt_age(lim), fmt_age(now - others))
    return None


def stage_heartbeats(session_dir):
    """A pipeline (e.g. massiveNGSpipe) writes <session>/stage_heartbeat/<stage>.json each loop round."""
    out = {}
    for f in glob.glob(os.path.join(session_dir or "/nonexistent", "stage_heartbeat", "*.json")):
        h = A.read_json(f)
        if h and h.get("stage"):
            out[h["stage"]] = h
    return out


def stage_forks(members, tab):
    """Stage loop processes: R children of the topmost R process in the job tree."""
    rs = [p for p in members if tab.get(p, {}).get("comm") == "R"]
    tops = [p for p in rs if tab.get(tab[p]["ppid"], {}).get("comm") != "R"]
    return [p for p in rs if tab[p]["ppid"] in tops and tab[p]["state"] != "Z"]


def fork_activity(forks, tab, st, now):
    """Per stage fork: last time its own + subtree CPU increased. Returns {pid: idle_seconds}."""
    fs = st.setdefault("forks", {})
    out, keep = {}, {}
    for p in forks:
        key = "%d:%s" % (p, tab[p]["start"])
        rec = fs.get(key, {"last": now, "cpu": {}})
        tot, new, _ = cpu_activity(tree(p, tab), tab, rec["cpu"])
        if tot > 0 and rec["cpu"]:
            rec["last"] = now
        rec["cpu"] = new
        keep[key] = rec
        out[p] = now - rec["last"]
    st["forks"] = keep
    return out


# ---------------------------------------------------------------- spec synthesis from runner jobs
def is_service(jid, j, now):
    if jid in SERVICE_IDS or jid.startswith(SERVICE_PREFIX) or j.get("watch") is False:
        return True
    if isinstance(j.get("watch"), dict) and j["watch"].get("off"):
        return True
    st = ts(j.get("started") or "")
    return bool(st and now - st > 2 * 86400)


# claude_task.sh headless Claude jobs (ct-*): runtime is unrelated to earlier ct-* jobs (thinking-only ones end in
# minutes), so use the script's 60-min cap and alert only past 75 min (factor 1.25); heartbeat/stale checks unchanged.
CT_EXPECT_MIN, CT_OVERDUE_FACTOR = 60.0, 1.25


def is_claude_task(jid, j):
    return jid.startswith("ct-") or "claude_task.sh" in " ".join(j.get("argv", []))


def expected_min(jid, j, jobs):
    w = j.get("watch") if isinstance(j.get("watch"), dict) else {}
    if w.get("expect"):
        return dur(w["expect"]) / 60, "given"
    if is_claude_task(jid, j):
        return CT_EXPECT_MIN, "claude_task.sh cap"
    pref = jid.rsplit("-", 1)[0] if "-" in jid else None
    durs = []
    for k, o in jobs.items():
        if pref and k != jid and k.startswith(pref) and o.get("status") == "done":
            a, b = ts(o.get("started") or ""), ts(o.get("ended") or "")
            if a and b and b > a:
                durs.append((b - a) / 60)
    if durs:
        return statistics.median(durs), "median of %d earlier %s* jobs" % (len(durs), pref)
    return None, "unknown"


def class_window(expect):
    if expect is None:
        return 20
    return 10 if expect <= 30 else 20 if expect <= 240 else 30


def auto_spec(jid, j, jobs, log_head):
    exp, why = expected_min(jid, j, jobs)
    w = j.get("watch") if isinstance(j.get("watch"), dict) else {}
    checks = [{"type": "heartbeat", "every_min": class_window(exp)}]
    if PROG.search(log_head):
        checks.append({"type": "pipeline", "stage_stall_min": 30})
    m = re.search(r"codex_task\.sh\s+(\S+)", " ".join(j.get("argv", [])))
    if m:
        tdir = os.path.join(C.INSTANCE, "codex_tasks", m[1])
        checks.append({"type": "mtime", "path": os.path.join(tdir, "events.jsonl"), "every_min": 10})
        checks.append({"type": "output_at_end", "path": os.path.join(tdir, "final.md")})
    for f in ([w["file"]] if isinstance(w.get("file"), str) else w.get("file", [])):
        p, by = split_at(f, 15 * 60); checks.append({"type": "file", "path": p, "by_min": by / 60})
    for f in ([w["log"]] if isinstance(w.get("log"), str) else w.get("log", [])):
        p, by = split_at(f, 20 * 60); checks.append({"type": "log", "regex": p, "by_min": by / 60})
    if w.get("out"):
        checks.append({"type": "output_at_end", "path": w["out"]})
    if exp:
        checks.append({"type": "overdue", "factor": CT_OVERDUE_FACTOR if is_claude_task(jid, j) else 2.0})
    return {"id": jid, "owner": j.get("owner", MASTER), "job": jid, "pid": None, "started": j.get("started"),
            "expect_min": round(exp, 1) if exp else None, "expect_source": why, "discord": w.get("discord", False),
            "auto": True, "created": A.now(), "checks": checks}


def sync_auto(jobs, now, out=print):
    have = specs()
    for jid, j in jobs.items():
        if j.get("status") != "running" or jid in have or is_service(jid, j, now):
            continue
        head = ""
        try:
            with open(j.get("log", "")) as f:
                f.seek(max(0, os.path.getsize(j["log"]) - 200000)); head = f.read()
        except (OSError, KeyError):
            pass
        sp = auto_spec(jid, j, jobs, head)
        A.write_json(spec_path(jid), sp)
        out("auto watch %s: %s" % (jid, ", ".join(c["type"] for c in sp["checks"])))


# ---------------------------------------------------------------- evaluation
def evaluate(sp, jobs, tab, now, factor, st):
    """Evaluate one watch. Returns (results, target_state, evidence) where results = [(check_key, ok, text)] (ok None =
    not applicable yet) and target_state in running|ended:<status>|gone."""
    job = jobs.get(sp.get("job")) if sp.get("job") else None
    pid, pstart = (job.get("pid"), job.get("pid_start")) if job else (sp.get("pid"), sp.get("pid_start"))
    alive = bool(pid) and pid in tab and tab[pid]["start"] == str(pstart) and tab[pid]["state"] != "Z"
    start = ts((job or {}).get("started") or sp.get("started") or "") or ts(sp.get("created", "")) or now
    if st.get("attempt") != (job or {}).get("attempts"):           # retried job: restart the clocks
        st.clear(); st["attempt"] = (job or {}).get("attempts")
    st.setdefault("t0", now)
    st.setdefault("last_activity", now)
    logp = (job or {}).get("log") or sp.get("log_path")
    grew, text = read_log(logp, st)
    members = tree(pid, tab) if alive else set()
    cpu, st["cpu"], per = cpu_activity(members, tab, st.get("cpu", {}))
    first = "sampled" not in st
    st["sampled"] = now
    # counters (explicit + pipeline progress lines)
    moved = False
    cnt = st.setdefault("counters", {})
    regs = [("c%d" % i, c["regex"]) for i, c in enumerate(sp["checks"]) if c["type"] == "counter"]
    for key, rx in regs:
        for m in re.finditer(rx, text, re.M):
            v = m.group(1) if m.groups() else m.group(0)
            v = v.split("/")[0]
            if cnt.get(key, {}).get("v") != v:
                cnt[key] = {"v": v, "t": now}; moved = moved or not first
    for m in PROG.finditer(text):
        k = "prog:" + m[1]
        if cnt.get(k, {}).get("v") != m[2]:
            cnt[k] = {"v": m[2], "t": now}; moved = moved or not first
    if alive and (grew or cpu > 0 or moved) and not first:
        st["last_activity"] = now
    if grew:
        st["last_log_growth"] = now
    if cpu > 0 and not first:
        st["last_cpu"] = now
    st.setdefault("seen", {})
    for i, c in enumerate(sp["checks"]):
        if c["type"] == "log" and text and re.search(c["regex"], text, re.M):
            st["seen"]["c%d" % i] = now
    pst = st.setdefault("pipe", {})
    if text:
        pipeline_feed(pst, text, now)
    quiet_until = start + (dur(sp.get("quiet_ok_min", 0) or 0) or 0)
    results = []
    tstate = "running" if alive else "gone"
    if job and job.get("status") != "running":
        tstate = "ended:" + str(job.get("status"))
    for i, c in enumerate(sp["checks"]):
        key, typ = "c%d:%s" % (i, c["type"]), c["type"]
        win = (c.get("every_min") or c.get("window_min") or 20) * 60 * factor
        if typ in ("heartbeat", "counter", "cpu", "mtime", "pipeline") and now < quiet_until:
            results.append((key, None, "quiet-ok until %s: %s" % (iso(quiet_until), sp.get("quiet_why", ""))))
            continue
        if typ == "heartbeat":
            if not alive:
                results.append((key, None, "target not running")); continue
            idle = now - st["last_activity"]
            ok = idle < win
            results.append((key, ok, "no log growth, no tree CPU, no counter move for %s (window %s)" % (fmt_age(idle), fmt_age(win))))
        elif typ == "cpu":
            if not alive:
                results.append((key, None, "target not running")); continue
            idle = now - st.get("last_cpu", st["t0"])
            results.append((key, idle < win, "tree CPU flat for %s (window %s)" % (fmt_age(idle), fmt_age(win))))
        elif typ == "counter":
            if not alive:
                results.append((key, None, "target not running")); continue
            last = cnt.get("c%d" % i, {}).get("t", st["t0"])
            results.append((key, now - last < win, "counter /%s/ = %s unchanged for %s (window %s)" % (
                c["regex"], cnt.get("c%d" % i, {}).get("v", "none yet"), fmt_age(now - last), fmt_age(win))))
        elif typ == "file":
            by = start + c.get("by_min", 15) * 60 * factor
            s = tstat(c["path"])
            if s == "TIMEOUT":
                results.append((key, None, "MOUNT: stat %s timed out" % c["path"])); continue
            present = s is not None and s.st_size > 0
            if present:
                st.setdefault("goals", {})[key] = now
            results.append((key, True if present else (None if now < by else False),
                            "file %s %s (due %s)" % (c["path"], "present" if present else "absent/empty", iso(by))))
        elif typ == "log":
            by = start + c.get("by_min", 20) * 60 * factor
            seen = "c%d" % i in st["seen"]
            if seen:
                st.setdefault("goals", {})[key] = now
            results.append((key, True if seen else (None if now < by else False),
                            "log line /%s/ %s (due %s)" % (c["regex"], "seen" if seen else "not seen", iso(by))))
        elif typ == "mtime":
            newest = start
            s = tstat(c["path"])
            if s == "TIMEOUT":
                results.append((key, None, "MOUNT: stat %s timed out" % c["path"])); continue
            if s is not None:
                newest = max(newest, s.st_mtime)
                if os.path.isdir(c["path"]):
                    try:
                        for e in os.scandir(c["path"]):
                            try:
                                newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                            except OSError:
                                pass
                    except OSError:
                        pass
            results.append((key, now - newest < win if alive else None, "newest mtime under %s %s ago (window %s)" % (
                c["path"], fmt_age(now - newest), fmt_age(win))))
        elif typ == "overdue":
            if sp.get("expect_min"):
                lim = sp["expect_min"] * 60 * c.get("factor", 2.0)
                results.append((key, (now - start) < lim or not alive, "running %s, expected %s (%s)" % (
                    fmt_age(now - start), fmt_age(sp["expect_min"] * 60), sp.get("expect_source", "given"))))
        elif typ == "output_at_end":
            if tstate == "ended:done":
                s = tstat(c["path"])
                ok = s not in (None, "TIMEOUT") and s.st_mtime >= start
                results.append((key, ok, "output %s %s after exit 0" % (c["path"], "written" if ok else "MISSING or older than job start")))
            else:
                results.append((key, None, "job not ended with exit 0"))
        elif typ == "pipeline":
            results.append(pipeline_check(key, c, sp, job, st, pst, members, tab, now, factor, text))
    # implicit alive check for pid watches: died before its goals were met
    if not job and not alive and sp.get("pid"):
        goals = [k for k, _, _ in results if k.split(":")[1] in ("file", "log")]
        unmet = [k for k in goals if k not in st.get("goals", {})]
        if unmet or not goals:
            results.append(("alive", False if unmet else None, "pid %s gone before %s" % (sp["pid"], ", ".join(unmet) or "-")))
    if job and job.get("status") == "running" and not alive and pid:
        gone_for = now - st.setdefault("gone_since", now)
        results.append(("alive", gone_for < 180, "job pid %s is gone but the runner still lists it running for %s "
                        "(runner dead?)" % (pid, fmt_age(gone_for))))
    ev = evidence(sp, job, st, members, tab, per, cnt, now)
    return results, tstate, ev


def pipeline_check(key, c, sp, job, st, pst, members, tab, now, factor, text):
    win = c.get("stage_stall_min", 30) * 60 * factor
    if text and job:
        find_session(job, st, text[-200000:], now)
    sd = st.get("session_dir")
    hbs = stage_heartbeats(sd)
    alive_pids = {p for p in members}
    if hbs:                                            # exact rule: stage -> pid -> subtree CPU
        bad = []
        fs = st.setdefault("hbcpu", {})
        for stg, h in sorted(hbs.items()):
            p = int(h.get("pid", 0) or 0)
            if h.get("phase") == "exited":
                continue
            if p not in tab or p not in alive_pids:
                if now - float(h.get("time", now)) > win:
                    bad.append("%s: stage pid %s gone, last heartbeat %s ago, no exit marker" % (stg, p, fmt_age(now - float(h["time"]))))
                continue
            k = "%d:%s" % (p, tab[p]["start"])
            rec = fs.get(k, {"last": now, "cpu": {}})
            tot, rec["cpu"], _ = cpu_activity(tree(p, tab), tab, rec["cpu"])
            if tot > 0:
                rec["last"] = now
            fs[k] = rec
            in_round = now - float(h.get("time", now))
            if h.get("phase") == "round" and in_round > win and now - rec["last"] > win:
                bad.append("%s: in round %s for %s (study %s, %s/%s done), stage pid %d and its subtree used 0 CPU for %s; %s" % (
                    stg, h.get("round"), fmt_age(in_round), h.get("study") or "?", h.get("done"), h.get("total"), p,
                    fmt_age(now - rec["last"]), blocked_on(p)))
        return (key, not bad, "stage heartbeat (exact): " + ("; ".join(bad) if bad else "all stages progressing"))
    # heuristic fallback (no heartbeat files): checklist triple unchanged AND a stage fork with 0 CPU subtree
    stalled = pipeline_stalled(pst, now, win)
    forks = fork_activity(stage_forks(members, tab), tab, st, now) if members else {}
    if st.get("fake_idle_forks"):                      # test hook (replay): {pid: idle_seconds}
        forks = {int(k): v for k, v in st["fake_idle_forks"].items()}
    idle = {p: s for p, s in forks.items() if s >= win}
    if not stalled:
        return (key, True, "pipeline: no active stage unchanged for %s" % fmt_age(win))
    diag = [loop_diag_silent(sd, s, now, win) for s, _ in stalled] if sd else []
    desc = "; ".join("%s %s since %s" % (s, "/".join(v["triple"]), fmt_age(now - v["since"])) for s, v in stalled)
    if not idle:
        return (key, True, "pipeline: %s unchanged but every stage worker still uses CPU (busy, not hung)" % desc)
    fk = "; ".join("stage worker pid %d subtree 0 CPU for %s (%s)" % (p, fmt_age(s), blocked_on(p)) for p, s in idle.items())
    return (key, False, "pipeline STAGE STALLED: %s; %s%s" % (desc, fk, ("; " + "; ".join(d for d in diag if d)) if any(diag) else ""))


def evidence(sp, job, st, members, tab, per, cnt, now):
    lines = []
    if job:
        lines.append("job %s (owner %s), started %s, attempt %s, log %s" % (job["id"], job.get("owner"), job.get("started"),
                                                                           job.get("attempts"), job.get("log")))
        lines.append("argv: %s" % shlex.join(job.get("argv", []))[:300])
    lines.append("last activity %s ago; last log growth %s; last tree CPU %s" % (
        fmt_age(now - st.get("last_activity", now)),
        fmt_age(now - st["last_log_growth"]) + " ago" if st.get("last_log_growth") else "never",
        fmt_age(now - st["last_cpu"]) + " ago" if st.get("last_cpu") else "never seen"))
    lines.append("last log line: %s" % st.get("last_line", "(none)"))
    if cnt:
        lines.append("counters: " + ", ".join("%s=%s (%s ago)" % (k, v["v"], fmt_age(now - v["t"])) for k, v in sorted(cnt.items())[:10]))
    procs = sorted((p for p in members if p in tab), key=lambda p: -tab[p]["own"])[:5]
    if procs:
        lines.append("process tree (%d procs), top 5 by CPU:" % len(members))
        for p in procs:
            r = tab[p]
            lines.append("  pid %d %s %s cpu %.0fs, +%.1fs last sample%s  %s" % (
                p, r["state"], r["comm"], r["own"] / CLK, per.get(p, 0) / CLK,
                ("  blocked: " + blocked_on(p)) if per.get(p, 0) == 0 and r["state"] in "SD" else "", cmdline(p, 70)))
    if st.get("session_dir"):
        lines.append("pipeline session: %s" % st["session_dir"])
    return "\n".join(lines)


# ---------------------------------------------------------------- alerts
def oslo_weekend(now):
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.fromtimestamp(now, ZoneInfo(C.TIMEZONE)).weekday() >= 5
    except Exception:
        return False


def last_terminal_prompt(now, quiet=TERMINAL_QUIET):
    """Epoch of the owner's newest typed prompt, token-free: the optional touch file TERMINAL_TS (a UserPromptSubmit hook
    may touch it), else the newest genuine user entry in the Claude Code transcripts modified within `quiet` (isMeta
    unset, plain text, not a tool result / task notification / agent message / wake injection)."""
    best = None
    try:
        best = os.path.getmtime(TERMINAL_TS)
    except OSError:
        pass
    for d in TRANSCRIPT_DIRS:
        for f in glob.glob(os.path.join(d, "*.jsonl")):
            try:
                if now - os.path.getmtime(f) > quiet:
                    continue
                with open(f, "rb") as fh:
                    fh.seek(0, 2); fh.seek(max(0, fh.tell() - (2 << 20)))
                    chunk = fh.read().decode("utf8", "replace").splitlines()
            except OSError:
                continue
            for line in reversed(chunk):
                if '"type":"user"' not in line.replace(" ", "") or '"isMeta":true' in line.replace(" ", ""):
                    continue
                try:
                    d2 = json.loads(line)
                except ValueError:
                    continue
                c = d2.get("message", {}).get("content")
                if isinstance(c, list):
                    if any(isinstance(x, dict) and x.get("type") != "text" for x in c):
                        continue
                    c = " ".join(x.get("text", "") for x in c if isinstance(x, dict))
                if not isinstance(c, str) or not c.strip() or c.lstrip().startswith("<") or \
                        c.startswith("Another Claude session") or d2.get("isSidechain"):
                    continue
                t = ts((d2.get("timestamp") or "").replace("Z", "+00:00"))
                if t:
                    best = max(best or 0, t)
                break
    return best


def terminal_active(now):
    t = last_terminal_prompt(now)
    return bool(t) and now - t < TERMINAL_QUIET


def recipient(sp, now):
    if sp.get("auto") and sp.get("owner") != MASTER and dt.datetime.fromtimestamp(now, dt.timezone.utc).strftime("%Y-%m-%d") < REPORT_MODE_UNTIL:
        return MASTER
    return sp.get("owner") or MASTER


def send(to, kind, subject, body, needs_ack, refs, dry, out=print):
    if dry:
        out("DRY %s -> %s [%s%s] %s\n%s" % (SENDER, to, kind, " NEEDS-ACK" if needs_ack else "", subject, body))
        return
    import io, contextlib
    ns = argparse.Namespace(sender=SENDER, to=to, kind=kind, subject=subject[:200], body=body, body_file=None,
                            needs_ack=needs_ack, reply_to=None, ref=refs)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        A.cmd_send(ns)


def discord(text, dry, out=print):
    if dry or os.environ.get("PW_NO_DISCORD"):
        out("DRY discord: " + text); return
    cmd = os.environ.get("PW_DISCORD_CMD", os.path.join(here, "discord_say.sh"))
    try:
        subprocess.run([cmd, text], timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def close_watch(sp, outcome, st, dry=False):
    if dry:
        return
    rec = dict(sp, closed=A.now(), outcome=outcome, episodes=st.get("episodes", {}),
               false_positive=any(e.get("false_positive") for e in st.get("episodes", {}).values()))
    A.write_json(os.path.join(CDIR, "%s.%s.json" % (sp["id"], time.strftime("%Y%m%dT%H%M%S"))), rec)
    for p in (spec_path(sp["id"]), os.path.join(SDIR, sp["id"] + ".json")):
        try:
            os.remove(p)
        except OSError:
            pass


def step(now=None, dry=False, only=None, out=print, tab=None):
    now = now or time.time()
    os.makedirs(SDIR, exist_ok=True); os.makedirs(CDIR, exist_ok=True)
    jobs = A.jobs_all()
    if not only and not dry:
        sync_auto(jobs, now, out)
    tab = tab if tab is not None else proc_table()
    factor = host_factor() * SCALE
    outbox = {}          # recipient -> [(subject, body, discord_text)]
    status_rows = []
    weekend = oslo_weekend(now)
    for wid, sp in specs().items():
        if only and wid != only:
            continue
        st = wstate(wid)
        try:
            results, tstate, ev = evaluate(sp, jobs, tab, now, factor, st)
        except Exception as e:      # one broken spec must not stop the service
            out("watch %s: evaluation error %r" % (wid, e)); continue
        snoozed = sp.get("snooze_until") and now < ts(sp["snooze_until"])
        eps = st.setdefault("episodes", {})
        to = recipient(sp, now)
        fired = []
        for key, ok, text in results:
            e = eps.setdefault(key, {"misses": 0, "state": "ok"})
            if ok is None:
                continue
            if ok:
                if e["state"] == "alerted":
                    outbox.setdefault(to, []).append(("info", "WATCH %s progressing again" % wid,
                                                      "%s: %s\nresolved %s" % (key, text, iso(now)), None))
                eps[key] = {"misses": 0, "state": "ok"}
                continue
            e["misses"] += 1
            e.setdefault("first_miss", now)
            e["text"] = text
            definitive = key == "alive" and not sp.get("job")      # a pid watch's process is gone: no second sample
            if (e["misses"] < MISS_SAMPLES and not definitive) or snoozed:
                continue
            win = 0
            for i, c in enumerate(sp["checks"]):
                if key.startswith("c%d:" % i):
                    win = (c.get("every_min") or c.get("stage_stall_min") or c.get("window_min") or 20) * 60 * factor
            kind = "request" if ":overdue" in key else "alert"
            if e["state"] == "ok":
                e.update(state="alerted", alerted_at=now, repeats=0)
                fired.append((key, text, kind, False))
            elif e["state"] == "alerted" and e.get("repeats", 0) == 0 and kind == "alert" and now - e["alerted_at"] >= max(win, REPEAT_MIN_S):
                e["repeats"] = 1
                fired.append((key, text, kind, True))
        for key, text, kind, repeat in fired:
            verdict = text.split(";")[0][:120]
            subj = "WATCH %s %s: %s" % (wid, "OVERDUE" if kind == "request" else ("STILL STALLED" if repeat else "STALLED"), verdict)
            body = "check %s%s\n%s\n\n%s\n\n%s\nsnooze: python3 %s snooze %s 60m --why '...'   close: ... close %s" % (
                key, " (repeat, last alert for this episode)" if repeat else "", text, ev,
                RECOVERY_PIPE if ":pipeline" in key else "This service never kills anything; recovery is the owner's call.",
                os.path.join(here, "progress_watch.py"), wid, wid)
            dmsg = None
            if repeat and sp.get("discord") and (sp.get("discord") == "always" or not weekend) and not terminal_active(now):
                dmsg = "progress-watch: %s still stalled (%s). Owner %s alerted twice." % (wid, verdict, sp.get("owner"))
            outbox.setdefault(to, []).append((kind, subj, body, dmsg))
        # auto-close
        if tstate != "running":
            ended = tstate.startswith("ended:")
            if ended or not sp.get("job"):
                if not dry:
                    close_watch(sp, tstate, st)
                out("watch %s closed (%s)" % (wid, tstate))
                continue
        if not dry:
            save_state(wid, st)
        bad = [k for k, ok, _ in results if ok is False]
        state = "SNOOZED" if snoozed else ("ALERTED" if any(eps.get(k, {}).get("state") == "alerted" for k in bad)
                                           else ("MISS" if bad else "ok"))
        status_rows.append("| %s | %s | %s | %s | %s | %s |" % (
            wid, sp.get("owner"), state, ", ".join(c["type"] + ("" if not c.get("every_min") else " %gm" % c["every_min"])
                                                   for c in sp["checks"]),
            fmt_age(now - st.get("last_activity", now)), (st.get("last_line") or "")[:80].replace("|", "/")))
    # who watches the runner
    g = A.read_json(GLOBAL_STATE, {}) or {}
    h = A.read_json(os.path.join(A.JOBS, "runner.health.json"), {}) or {}
    rage = now - (ts(h.get("time", "")) or 0)
    if rage > 120 and not g.get("runner_alerted"):
        outbox.setdefault(MASTER, []).append(("alert", "WATCH runner: job runner health is %s old" % fmt_age(rage),
                                              "state/jobs/runner.health.json last %s; jobs are not being started or "
                                              "finished." % h.get("time"), None))
        g["runner_alerted"] = now
    elif rage <= 120 and g.get("runner_alerted"):
        g.pop("runner_alerted")
    for to, items in outbox.items():
        alerts = [x for x in items if x[0] == "alert"]
        if len(alerts) > 1:          # several watches tripped in the same minute: one message
            subj = "WATCH %d STALLED: %s" % (len(alerts), ", ".join(x[1].split()[1] for x in alerts))[:200]
            send(to, "alert", subj, "\n\n========\n\n".join(x[1] + "\n" + x[2] for x in alerts), True,
                 [x[1].split()[1] for x in alerts], dry, out)
        elif alerts:
            send(to, "alert", alerts[0][1], alerts[0][2], True, [alerts[0][1].split()[1]], dry, out)
        for kind, subj, body, _ in items:
            if kind != "alert":
                send(to, kind, subj, body, False, [subj.split()[1]], dry, out)
        for _, _, _, d in items:
            if d:
                discord(d, dry, out)
    if not dry and not only:
        A.write_json(GLOBAL_STATE, g)
        write_status(status_rows, now)
        A.write_json(HEALTH, dict(time=A.now(), pid=os.getpid(), watches=len(status_rows), factor=factor))
        prune_closed(now)
    return outbox


def write_status(rows, now):
    text = ("# progress-watch status\n\nUpdated %s. Service: agent_sync/progress_watch.py (job progress-watch).\n\n"
            "| watch | owner | state | checks | last activity | last log line |\n| --- | --- | --- | --- | --- | --- |\n"
            % iso(now)) + "\n".join(rows) + "\n"
    old = open(STATUS).read() if os.path.exists(STATUS) else ""
    if re.sub(r"Updated \S+", "", old) != re.sub(r"Updated \S+", "", text) or now - os.path.getmtime(STATUS) > 600:
        tmp = STATUS + ".tmp"
        open(tmp, "w").write(text); os.replace(tmp, STATUS)


def prune_closed(now):
    for f in glob.glob(os.path.join(CDIR, "*.json")):
        try:
            if now - os.path.getmtime(f) > 14 * 86400:
                os.remove(f)
        except OSError:
            pass


# ---------------------------------------------------------------- CLI
def cmd_add(a):
    if not (a.job or a.pid):
        sys.exit("give --job ID or --pid PID")
    wid = a.id or a.job or "pid%d" % a.pid
    sp = {"id": wid, "owner": a.owner, "job": a.job, "pid": a.pid, "started": A.now() if a.pid else None,
          "created": A.now(), "auto": False, "discord": ("always" if a.discord == "always" else bool(a.discord)),
          "expect_min": dur(a.expect) / 60 if a.expect else None, "expect_source": "given", "checks": []}
    if a.pid:
        t = proc_table()
        if a.pid not in t:
            sys.exit("pid %d is not running" % a.pid)
        sp["pid_start"] = t[a.pid]["start"]
        sp["log_path"] = os.path.abspath(a.log_path) if a.log_path else None
    elif a.job:
        j = A.read_json(A.job_path(a.job))
        if not j:
            sys.exit("no runner job " + a.job)
        sp["started"] = j.get("started")
    exp = sp["expect_min"]
    sp["checks"].append({"type": "heartbeat", "every_min": dur(a.heartbeat) / 60 if a.heartbeat else class_window(exp)})
    for f in a.file or []:
        p, by = split_at(f, 15 * 60); sp["checks"].append({"type": "file", "path": os.path.abspath(p), "by_min": by / 60})
    for f in a.mtime or []:
        p, ev = split_at(f, 20 * 60); sp["checks"].append({"type": "mtime", "path": os.path.abspath(p), "every_min": ev / 60})
    for f in a.log or []:
        p, by = split_at(f, 20 * 60); sp["checks"].append({"type": "log", "regex": p, "by_min": by / 60})
    for f in a.counter or []:
        p, ev = split_at(f, 20 * 60); sp["checks"].append({"type": "counter", "regex": p, "every_min": ev / 60})
    if a.cpu:
        sp["checks"].append({"type": "cpu", "window_min": dur(a.cpu) / 60})
    if a.pipeline:
        sp["checks"].append({"type": "pipeline", "stage_stall_min": 30})
    for f in a.out or []:
        sp["checks"].append({"type": "output_at_end", "path": os.path.abspath(f)})
    if exp:
        sp["checks"].append({"type": "overdue", "factor": 2.0})
    if a.quiet_ok:
        sp["quiet_ok_min"] = dur(a.quiet_ok) / 60; sp["quiet_why"] = a.why or ""
    os.makedirs(WDIR, exist_ok=True)
    A.write_json(spec_path(wid), sp)
    print("watch %s armed: %s" % (wid, ", ".join("%s%s" % (c["type"], (" %gm" % (c.get("every_min") or c.get("by_min") or c.get("window_min")))
                                                            if (c.get("every_min") or c.get("by_min") or c.get("window_min")) else "")
                                                 for c in sp["checks"])))


def cmd_list(a):
    h = A.read_json(HEALTH, {}) or {}
    print("service: %s" % ("alive (%s ago)" % fmt_age(A.age_s(h["time"])) if h and A.age_s(h["time"]) < 180 else "NOT RUNNING"))
    for wid, sp in specs().items():
        st = wstate(wid)
        eps = st.get("episodes", {})
        bad = [k for k, e in eps.items() if e.get("misses")]
        sn = " SNOOZED until %s (%s)" % (sp["snooze_until"], sp.get("snooze_why", "")) if sp.get("snooze_until") and A.age_s(sp["snooze_until"]) < 0 else ""
        print("%-32s owner=%-14s %s %-8s checks=%s last_activity=%s%s" % (
            wid, sp.get("owner"), "auto" if sp.get("auto") else "manual",
            "ALERTED" if any(eps[k].get("state") == "alerted" for k in bad) else ("MISS" if bad else "ok"),
            ",".join(c["type"] for c in sp["checks"]),
            fmt_age(time.time() - st["last_activity"]) if st.get("last_activity") else "-", sn))


def cmd_show(a):
    print(json.dumps({"spec": A.read_json(spec_path(a.id)), "state": {k: v for k, v in wstate(a.id).items()
                                                                       if k not in ("cpu", "forks", "hbcpu")}}, indent=1))


def cmd_snooze(a):
    sp = A.read_json(spec_path(a.id)) or sys.exit("no watch " + a.id)
    until = time.time() + dur(a.duration)
    sp.update(snooze_until=iso(until), snooze_why=a.why or "")
    A.write_json(spec_path(a.id), sp)
    st = wstate(a.id)
    for e in st.get("episodes", {}).values():       # snoozed within 10 min of an alert: likely a false positive
        if e.get("state") == "alerted" and time.time() - e.get("alerted_at", 0) < 600:
            e["false_positive"] = True
    save_state(a.id, st)
    print("watch %s snoozed until %s" % (a.id, sp["snooze_until"]))


def cmd_unsnooze(a):
    sp = A.read_json(spec_path(a.id)) or sys.exit("no watch " + a.id)
    sp.pop("snooze_until", None); sp.pop("snooze_why", None)
    A.write_json(spec_path(a.id), sp); print("watch %s active" % a.id)


def cmd_close(a):
    sp = A.read_json(spec_path(a.id)) or sys.exit("no watch " + a.id)
    if sp.get("job"):     # keep the job from getting a fresh auto-watch
        sp2 = dict(sp, checks=[], closed_by_hand=True)
        close_watch(sp, "closed by hand", wstate(a.id))
        A.write_json(spec_path(a.id), dict(sp2, id=a.id, auto=False, note="closed by hand; no checks"))
    else:
        close_watch(sp, "closed by hand", wstate(a.id))
    print("watch %s closed" % a.id)


def cmd_check(a):
    step(dry=True, only=a.id)
    if a.id:
        for k, ok, t in evaluate(A.read_json(spec_path(a.id)), A.jobs_all(), proc_table(), time.time(), host_factor(),
                                 dict(wstate(a.id)))[0]:
            print("%-16s %-5s %s" % (k, {True: "ok", False: "MISS", None: "-"}[ok], t))


def cmd_loop(a):
    import fcntl
    os.makedirs(WDIR, exist_ok=True)
    lockf = open(os.path.join(WDIR, ".loop.lock"), "w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another progress_watch loop is active")
    try:
        os.nice(19 - os.nice(0))
    except OSError:
        pass
    while True:
        try:
            step(out=lambda s: print(time.strftime("%H:%M:%S "), s, flush=True))
        except Exception as e:
            print("step error: %r" % e, flush=True)
        time.sleep(a.interval)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("add"); r.add_argument("--job"); r.add_argument("--pid", type=int); r.add_argument("--owner", required=True)
    r.add_argument("--id"); r.add_argument("--expect"); r.add_argument("--heartbeat")
    for o in ("--file", "--mtime", "--log", "--counter", "--out"):
        r.add_argument(o, action="append")
    r.add_argument("--cpu"); r.add_argument("--log-path"); r.add_argument("--pipeline", action="store_true")
    r.add_argument("--quiet-ok"); r.add_argument("--why"); r.add_argument("--discord", nargs="?", const=True, default=False)
    r.set_defaults(f=cmd_add)
    s.add_parser("list").set_defaults(f=cmd_list)
    r = s.add_parser("show"); r.add_argument("id"); r.set_defaults(f=cmd_show)
    r = s.add_parser("snooze"); r.add_argument("id"); r.add_argument("duration"); r.add_argument("--why"); r.set_defaults(f=cmd_snooze)
    r = s.add_parser("unsnooze"); r.add_argument("id"); r.set_defaults(f=cmd_unsnooze)
    r = s.add_parser("close"); r.add_argument("id"); r.set_defaults(f=cmd_close)
    r = s.add_parser("check"); r.add_argument("id", nargs="?"); r.add_argument("--dry-run", action="store_true", default=True)
    r.set_defaults(f=cmd_check)
    r = s.add_parser("once"); r.add_argument("--dry-run", action="store_true")
    r.set_defaults(f=lambda a: step(dry=a.dry_run))
    r = s.add_parser("loop"); r.add_argument("--interval", type=float, default=60); r.set_defaults(f=cmd_loop)
    a = p.parse_args()
    a.f(a)


if __name__ == "__main__":
    main()
