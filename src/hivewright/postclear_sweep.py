#!/usr/bin/env python3
"""postclear_sweep.py - token-free process sweep for coordinator (INSTALLED 2026-12-02, approved Owner w68; plan and
installed 2026-12-02). Runs from session_context2.sh at every SessionStart
(--apply --no-wait), as runner job process-sweep every 30 min (--apply --digest) and as tick.py's SWEEP block (dry run).

Why: after the /clear of 2026-12-02 Owner had to ask by hand for a review of dead sub-agents, hung waiters, zombies and the
collection job. The SessionStart hook (session_context2.sh -> clear_path.py post) only reads transcripts, the job store and
the board; nothing looked at the PROCESS TABLE. This tool does, in < 2 s, without an LLM.

  postclear_sweep.py                 dry run (default): classify, print a short report, change nothing
  postclear_sweep.py --apply         also stop the AUTO classes (see below); every action is logged as one JSON line
  postclear_sweep.py --json          machine-readable findings
  postclear_sweep.py --selftest      classifier tests on synthetic command lines (no processes touched)
  --no-wait      SIGTERM only (no 3 s wait + SIGKILL; for the SessionStart hook budget; the next run sends SIGKILL)
  --quiet-clean  print nothing when there are no findings and no long-job lines (tick.py SWEEP block)
  --digest       (runner job) send ONE agent_sync message to coordinator (kind alert, from process-sweep) only when
                 something was stopped or a REPORT finding is new (dedupe class+pid+starttick, state/postclear_sweep_seen.json)
Disable: env POSTCLEAR_SWEEP=off (prints nothing, changes nothing); POSTCLEAR_SWEEP=dry forces a dry run even with --apply.
Options: --min-age H (default 1.0; AUTO actions need this age), --file-wait-h H (default 12), --codex-stale-h H (default 3),
         --session ID (current Claude session; default = newest transcript), --log FILE, --max-lines N, --no-status

Classes (AUTO = may be stopped with --apply; everything else is report-only):
  SELF_PGREP      AUTO  until/while loop waiting for `pgrep -f PAT` to go away, but PAT matches only the loop itself
                        (or its own children) -> can never end. Same for samplers `while pgrep -f "$2"` whose $2 is in argv.
  DEAD_PID_WAIT   AUTO  loop on `kill -0 N` / `/proc/N` / `ps -p N` / `tail --pid N` where N is gone (or reused later)
  ENDED_JOB_WAIT  AUTO  loop polling an agent_sync job (job show X / state/jobs/X.json) that ended > 1 h ago
  GONE_PATH_LOOP  AUTO  `while true` loop whose cwd was deleted or whose referenced directory no longer exists (fifo dir)
  STALE_FILE_WAIT AUTO  loop waiting for a file that does not exist, older than --file-wait-h, started by a former session
  IDLE_SAMPLER    AUTO  sampler loop whose output file shows only zero / identical samples (procs=0) for its last lines
  STUCK_CODEX     report  `codex exec` with no output growth for > --codex-stale-h (AUTO only if its runner owner is retired)
  RETIRED_JOB     report  runner job still RUNNING whose owner is retired (retired_owners in this file / env SWEEP_RETIRED)
  DEV_APP         report  Shiny dev app (run_app*.R) running > 1 h, with its listening port: ask Owner
  ZOMBIE          report  <defunct> children grouped by parent (harmless unless thousands)
  OLD_FOREIGN     report  other tool-call shells from a former Claude session still alive > --min-age (unknown purpose)
Safety (also under --apply): never pid <= 1, never a foreign uid, never an ancestor of this process, never claude itself,
never anything inside an agent_sync runner job tree (`agent_sync.py job exec`), never an R process, never a process whose
tree contains anything but trivial shell tools (sleep, cat, head, tail, pgrep, ps, grep, awk, sed, wc, find, du, date,
timeout, bash, sh). The pid start time is re-read right before the signal; the whole process group is signalled only when
the target leads its own group and every member is trivial, else the target and its descendants one by one; SIGTERM, then
SIGKILL after 3 s.
"""
import argparse, glob, json, os, re, signal, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

SYNC = C.INSTANCE
PROJECT = os.path.join(C.CLAUDE_PROJECTS, C.PROJECT_KEY)
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("SWEEP_STATE") or C.STATE_DIR
RETIRED = set((os.environ.get("SWEEP_RETIRED") or ",".join(C.RETIRED)).split(",")) - {""}
WHITELIST = re.compile(r"hook_waiter|stop_guard|session_context|claude_wake_watch|agent_sync\.py (follow|wait|job runner)|"
                       r"postclear_sweep|presence_supervisor|progress_watch\.py|mem_guard|discord_bridge|agent_discord")
TRIVIAL = {"sleep", "cat", "head", "tail", "pgrep", "ps", "grep", "awk", "sed", "wc", "find", "du", "date", "timeout",
           "bash", "sh", "tr", "cut", "sort", "uniq", "ls", "stat", "test", "true"}
SERVICE_JOBS = re.compile(r"^(discord-bridge|claude-mem-guard|resource-publisher|presence-supervisor|progress-watch|ops-|"
                          r"hivemind-|host-mem-history|process-sweep)")
PROG = [re.compile(r"\b(?:add |merge |)?(batch|chunk|wave|step|part)\s+(\d+)\s*/\s*(\d+)", re.I),
        re.compile(r"\[>\]\s+(pipe_\w+)\s+(\d+)/(\d+)")]
ISO = re.compile(r"(20\d\d-\d\d-\d\dT\d\d:\d\d:\d\dZ?)")
UID = os.getuid()
CLK = os.sysconf("SC_CLK_TCK")
BTIME = next(int(l.split()[1]) for l in open("/proc/stat") if l.startswith("btime"))
NOW = time.time()


# ---------------------------------------------------------------- process table
def rd(p, mode="r"):
    try:
        with open(p, mode) as f:
            return f.read()
    except Exception:
        return None


def proc(pid):
    st = rd(f"/proc/{pid}/stat")
    if not st:
        return None
    try:
        if os.stat(f"/proc/{pid}").st_uid != UID:
            return None
    except Exception:
        return None
    comm = st[st.index("(") + 1: st.rindex(")")]
    f = st[st.rindex(")") + 2:].split()
    raw = rd(f"/proc/{pid}/cmdline", "rb") or b""
    argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
    return dict(pid=pid, comm=comm, state=f[0], ppid=int(f[1]), pgid=int(f[2]), sid=int(f[3]),
                start=BTIME + int(f[19]) / CLK, starttick=int(f[19]), argv=argv, cmd=" ".join(argv))


def table():
    t = {}
    for d in os.listdir("/proc"):
        if d.isdigit():
            p = proc(int(d))
            if p:
                t[p["pid"]] = p
    kids = {}
    for p in t.values():
        kids.setdefault(p["ppid"], []).append(p["pid"])
    return t, kids


def env_of(pid, key):
    raw = rd(f"/proc/{pid}/environ", "rb") or b""
    for kv in raw.split(b"\0"):
        if kv.startswith(key.encode() + b"="):
            return kv.split(b"=", 1)[1].decode("utf-8", "replace")
    return None


def ancestors(t, pid):
    out = []
    while pid in t and pid > 1:
        pid = t[pid]["ppid"]
        out.append(pid)
    return out


def descendants(kids, pid):
    out, stack = [], [pid]
    while stack:
        for c in kids.get(stack.pop(), []):
            out.append(c); stack.append(c)
    return out


def runner_job(t, pid):
    for a in [pid] + ancestors(t, pid):
        m = re.search(r"agent_sync\.py job exec (\S+)", t.get(a, {}).get("cmd", ""))
        if m:
            return m.group(1)
    return None


def tool_cmd(cmd):
    """The command a Claude Code Bash tool call runs (inside eval '...'), else the plain command line."""
    m = re.search(r"&& eval '(.*)' < /dev/null && pwd -P", cmd, re.S)
    if not m:
        m = re.search(r"&& eval '(.*)'", cmd, re.S)
    return m.group(1).replace("'\"'\"'", "'") if m else cmd


def age_h(p):
    return (NOW - p["start"]) / 3600


def fmt_age(h):
    return f"{h*60:.0f}m" if h < 1.5 else f"{h:.1f}h" if h < 48 else f"{h/24:.1f}d"


def current_session():
    js = sorted(glob.glob(os.path.join(PROJECT, "*.jsonl")), key=os.path.getmtime, reverse=True)
    return os.path.basename(js[0])[:-6] if js else None


# ---------------------------------------------------------------- loop analysis
PGREP = re.compile(r"pgrep\s+(?:-[a-zA-Z]+\s+)*?-[a-zA-Z]*f[a-zA-Z]*\s+(?:-[a-zA-Z]+\s+)*(?:\"([^\"]+)\"|'([^']+)'|(\S+))")
ABSENCE = re.compile(r"(until\s+!\s*pgrep|while\s+pgrep|while\s+\[\[?\s*-n\s+\"?\$\(pgrep)")
FILEWAIT = re.compile(r"(?:until|while\s+!)\s*\[\[?\s*-[fesd]\s+\"?([^\]\"\s;]+)\"?|while\s+\[\[?\s*!\s*-[fesd]\s+\"?([^\]\"\s;]+)\"?")
PIDWAIT = re.compile(r"kill\s+-0\s+(\d+)|/proc/(\d+)\b|ps\s+-p\s+(\d+)|--pid[= ](\d+)")
JOBWAIT = re.compile(r"job\s+show\s+([\w.@-]+)|state/jobs/([\w.@-]+)\.json")
LOOP = re.compile(r"\b(until|while)\b")


def script_text(p):
    """For `bash script.sh args`: the script body with $1..$9 and simple var=$N assignments substituted."""
    argv = p["argv"]
    i = next((k for k, a in enumerate(argv[:3]) if a.endswith(".sh")), None)
    if i is None:
        return ""
    path = argv[i] if os.path.isabs(argv[i]) else os.path.join(os.readlink(f"/proc/{p['pid']}/cwd") if os.path.exists(f"/proc/{p['pid']}/cwd") else "", argv[i])
    body = rd(path) or ""
    pos = {str(k): a for k, a in enumerate(argv[i + 1:], 1)}
    for var, n in re.findall(r"\b(\w+)=\$\{?(\d)\}?", body):
        if n in pos:
            body = re.sub(r"\$\{?" + var + r"\b\}?", lambda _m, v=pos[n]: v, body)
    return re.sub(r"\$\{?(\d)\}?", lambda m: pos.get(m.group(1), m.group(0)), body)


def pattern_hits(pat, t, exclude):
    try:
        rx = re.compile(pat)
    except re.error:
        rx = re.compile(re.escape(pat))
    return [q for q in t.values() if q["pid"] not in exclude and q["state"] != "Z" and rx.search(q["cmd"])]


def tree_trivial(t, kids, pid):
    return all(t[d]["comm"] in TRIVIAL for d in [pid] + descendants(kids, pid) if d in t)


def classify_loop(p, t, kids, opts, me_excl):
    """Return (class, evidence) or None for a shell loop process."""
    text = tool_cmd(p["cmd"]) + "\n" + script_text(p)
    if not LOOP.search(text):
        return None
    cwd = os.path.realpath(f"/proc/{p['pid']}/cwd") if os.path.exists(f"/proc/{p['pid']}/cwd") else ""
    excl = set([p["pid"]] + descendants(kids, p["pid"]) + ancestors(t, p["pid"])) | me_excl
    # 1 self-matching pgrep (absence waits and samplers)
    for m in PGREP.finditer(text):
        pat = next(g for g in m.groups() if g)
        if "$" in pat:
            continue
        if ABSENCE.search(text) or re.search(r"while\s+pgrep", text):
            hits = pattern_hits(pat, t, excl)
            if not hits:
                return "SELF_PGREP", f'pgrep -f "{pat[:60]}" matches only the loop itself'
    # 2 dead pid
    for m in PIDWAIT.finditer(text):
        n = int(next(g for g in m.groups() if g))
        q = t.get(n) if n in t else proc(n)
        if not q and not os.path.exists(f"/proc/{n}"):
            return "DEAD_PID_WAIT", f"waits on pid {n}, which is gone"
        if q and q["start"] > p["start"]:
            return "DEAD_PID_WAIT", f"waits on pid {n}, reused after the loop started ({q['comm']})"
    # 3 ended runner job
    for m in JOBWAIT.finditer(text):
        jid = next(g for g in m.groups() if g)
        j = rjson(os.path.join(C.STATE_DIR, "jobs", jid + ".json"))
        if j and j.get("status") in ("done", "failed", "cancelled") and j.get("ended"):
            ended = iso_ts(j["ended"])
            if ended and NOW - ended > 3600:
                return "ENDED_JOB_WAIT", f"polls job {jid}: {j['status']} {fmt_age((NOW-ended)/3600)} ago"
    # 4 gone cwd / referenced dir
    if cwd.endswith("(deleted)") or (cwd and not os.path.isdir(cwd)):
        return "GONE_PATH_LOOP", f"cwd deleted ({cwd[:80]})"
    if re.search(r"while\s+(true|:)", text):
        for path in re.findall(r"(/[\w./@+-]{6,})", tool_cmd(p["cmd"])):
            d = os.path.dirname(path.rstrip("/"))
            if d.startswith(("/tmp/", "/home/")) and not os.path.exists(d):
                return "GONE_PATH_LOOP", f"referenced directory gone: {d[:80]}"
    # 5 file that never appeared
    for m in FILEWAIT.finditer(text):
        f = next(g for g in m.groups() if g)
        if "$" in f:
            continue
        fp = f if os.path.isabs(f) else os.path.join(cwd, f)
        if not os.path.exists(fp) and age_h(p) >= opts.file_wait_h:
            return "STALE_FILE_WAIT", f"waits {fmt_age(age_h(p))} for missing {fp[-90:]}"
    return None


def idle_sampler(p):
    """Sampler whose output file (an existing file among its args or >> target) has only zero/identical samples."""
    text = tool_cmd(p["cmd"])
    if not re.search(r"sampl|rss|monitor", text + " " + " ".join(p["argv"][:2]), re.I):
        return None
    cands = [a for a in p["argv"][1:] if os.path.isfile(a) and not a.endswith(".sh")]
    cands += [m for m in re.findall(r">>\s*\"?([^\s\";]+)", text) if os.path.isfile(m)]
    for f in cands:
        lines = (rd(f) or "").splitlines()[-30:]
        if len(lines) < 10:
            continue
        if all(re.search(r"procs=0\b", l) for l in lines):
            return f"last {len(lines)} samples procs=0 in {f[-70:]} (file changed {fmt_age((NOW-os.path.getmtime(f))/3600)} ago)"
        if len(set(ISO.sub("", re.sub(r"^\d\d:\d\d:\d\d", "", l)) for l in lines)) == 1:
            return f"last {len(lines)} samples identical in {f[-70:]}"
    return None


# ---------------------------------------------------------------- other classes
def rjson(p):
    try:
        return json.load(open(p))
    except Exception:
        return None


def iso_ts(s):
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def listen_ports():
    """socket inode -> port for LISTEN sockets."""
    out = {}
    for fn in ("/proc/net/tcp", "/proc/net/tcp6"):
        for l in (rd(fn) or "").splitlines()[1:]:
            f = l.split()
            if len(f) > 9 and f[3] == "0A":
                out[f[9]] = int(f[1].rsplit(":", 1)[1], 16)
    return out


def ports_of(pids, lp):
    ports = set()
    for pid in pids:
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                m = re.match(r"socket:\[(\d+)\]", os.readlink(f"/proc/{pid}/fd/{fd}"))
                if m and m.group(1) in lp:
                    ports.add(lp[m.group(1)])
        except Exception:
            pass
    return sorted(ports)


def codex_outputs(p):
    files = []
    a = p["argv"]
    for k, x in enumerate(a):
        if x in ("-o", "--output-last-message") and k + 1 < len(a):
            files.append(a[k + 1])
        if x == "-C" and k + 1 < len(a):
            files += glob.glob(os.path.join(a[k + 1], "*.jsonl")) + glob.glob(os.path.join(a[k + 1], "*.log"))
    for fd in ("1", "2"):
        try:
            tgt = os.readlink(f"/proc/{p['pid']}/fd/{fd}")
            if tgt.startswith("/") and os.path.isfile(tgt):
                files.append(tgt)
        except Exception:
            pass
    ages = [(NOW - os.path.getmtime(f)) / 3600 for f in files if os.path.exists(f)]
    return (min(ages) if ages else None), files


# ---------------------------------------------------------------- long-job status
def job_logs(j):
    logs = [j.get("log")]
    a = j.get("argv") or []
    for k, x in enumerate(a):
        if x.endswith("run_r.sh") and k + 1 < len(a):
            logs.append(a[k + 1])
        if x == "--log" and k + 1 < len(a):
            logs.append(a[k + 1])
    return [l for l in logs if l and os.path.isfile(l)]


def tail(path, n=65536):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - n))
            return f.read().decode("utf-8", "replace")
    except Exception:
        return ""


def progress(j, seen):
    best = None
    for lg in job_logs(j):
        body = rd(lg) if os.path.getsize(lg) < 4e6 else tail(lg, 1 << 20)
        lines = (body or "").splitlines()
        last_iso, first = None, None
        for i, l in enumerate(lines):
            m = ISO.search(l)
            for rx in PROG:
                mm = rx.search(l)
                if mm:
                    n, tot = int(mm.group(2)), int(mm.group(3))
                    if first is None:
                        first = (last_iso, n)
                    best = dict(log=lg, line=l.strip()[:110], n=n, m=tot, first=first, mtime=os.path.getmtime(lg))
            if m:
                last_iso = iso_ts(m.group(1))
    if not best:
        return None
    key = f"{j['id']}|{best['n']}/{best['m']}"
    seen.setdefault(key, NOW)
    t0 = best["first"][0] or iso_ts(j.get("started") or "") or NOW
    done = best["n"] - best["first"][1]          # batches finished since the first progress line (current one running)
    eta = None
    if done > 0 and best["m"] > best["n"]:
        rate = (NOW - t0) / done
        eta = rate * (best["m"] - best["n"] + 0.5)
        best["rate_min"] = rate / 60
    best["eta_h"] = eta / 3600 if eta else None
    return best


# ---------------------------------------------------------------- main sweep
def sweep(opts):
    t, kids = table()
    me = os.getpid()
    me_excl = set([me] + ancestors(t, me) + descendants(kids, me))
    sess = opts.session or current_session()
    claude_pids = {p["pid"] for p in t.values() if p["comm"] == "claude"}
    lp = listen_ports()
    F = []

    def add(cls, p, ev, auto=False, extra=None):
        d = dict(cls=cls, pid=p["pid"] if p else None, starttick=p["starttick"] if p else None,
                 age_h=round(age_h(p), 2) if p else None, auto=auto, evidence=ev,
                 cmd=(tool_cmd(p["cmd"]) if p else "")[:160])
        d.update(extra or {})
        F.append(d)

    for p in sorted(t.values(), key=lambda x: x["start"]):
        if p["pid"] in me_excl or p["pid"] <= 1 or p["state"] == "Z":
            continue
        job = runner_job(t, p["pid"])
        parent_claude = p["ppid"] in claude_pids
        psess = env_of(p["pid"], "CLAUDE_CODE_SESSION_ID")
        foreign = bool(psess and sess and psess != sess)
        if p["comm"] in ("bash", "sh") and not WHITELIST.search(p["cmd"]):
            r = classify_loop(p, t, kids, opts, me_excl)
            idle = idle_sampler(p)
            if idle:
                r = ("IDLE_SAMPLER", idle + ("; " + r[1] if r else ""))
            if r:
                ok = (not job) and age_h(p) >= opts.min_age and tree_trivial(t, kids, p["pid"])
                if r[0] == "STALE_FILE_WAIT":
                    ok = ok and (foreign or not parent_claude)
                add(r[0], p, r[1], auto=ok, extra=dict(job=job, session=(psess or "")[:8], foreign_session=foreign,
                                                         task=task_id(p)))
                continue
            if parent_claude and foreign and age_h(p) >= opts.min_age and not job:
                add("OLD_FOREIGN", p, f"tool shell of former session {psess[:8]}, alive {fmt_age(age_h(p))}",
                    extra=dict(task=task_id(p)))
        elif p["comm"] == "codex" and "exec" in p["argv"]:
            a, files = codex_outputs(p)
            if a is not None and a >= opts.codex_stale_h:
                owner = (rjson(os.path.join(C.STATE_DIR, "jobs", job + ".json")) or {}).get("owner") if job else None
                add("STUCK_CODEX", p, f"no output for {fmt_age(a)} ({os.path.basename(files[0]) if files else '?'})",
                    auto=bool(owner in RETIRED), extra=dict(job=job, owner=owner))
        elif p["comm"] == "R" and re.search(r"run_app|shiny|runApp", p["cmd"]) and age_h(p) >= 1:
            pids = [p["pid"]] + descendants(kids, p["pid"])
            add("DEV_APP", p, f"ports {ports_of(pids, lp) or '?'}; job {job or '-'}; ask Owner before stopping",
                extra=dict(script=next((a.split('=', 1)[1] for a in p["argv"] if a.startswith("--file=")), "")[-90:]))
    # zombies
    z = {}
    for p in t.values():
        if p["state"] == "Z":
            z.setdefault(p["ppid"], []).append(p["pid"])
    for pp, zs in z.items():
        par = t.get(pp, {})
        F.append(dict(cls="ZOMBIE", pid=pp, auto=False, age_h=None,
                      evidence=f"{len(zs)} <defunct> under {par.get('comm', '?')} {pp}", cmd=par.get("cmd", "")[:100]))
    # runner jobs of retired owners
    for jf in glob.glob(os.path.join(C.STATE_DIR, "jobs", "*.json")):
        j = rjson(jf) or {}
        if j.get("status") == "running" and (j.get("owner") in RETIRED):
            F.append(dict(cls="RETIRED_JOB", pid=j.get("pid"), auto=False, age_h=None,
                          evidence=f"job {j['id']} owner {j['owner']} (retired) still RUNNING; stop via its STOP file / "
                                   f"agent_sync.py job cancel by the owner's delegate", cmd=" ".join(j.get("argv", []))[:120]))
    return F, sess


def task_id(p):
    for fd in ("1", "2"):
        try:
            m = re.search(r"/tasks/([\w-]+)\.output", os.readlink(f"/proc/{p['pid']}/fd/{fd}"))
            if m:
                return m.group(1)
        except Exception:
            pass
    return None


def status(seen):
    out = []
    for jf in glob.glob(os.path.join(C.STATE_DIR, "jobs", "*.json")):
        j = rjson(jf) or {}
        if j.get("status") != "running" or SERVICE_JOBS.match(j.get("id", "")):
            continue
        st = iso_ts(j.get("started") or "")
        if st and NOW - st > 3 * 86400:
            continue
        pr = progress(j, seen)
        if pr:
            stale = (NOW - pr["mtime"]) / 3600
            eta = f", ETA {fmt_age(pr['eta_h'])} (~{pr['rate_min']:.0f} min/step, finish ~{time.strftime('%H:%M', time.gmtime(NOW + pr['eta_h']*3600))} UTC)" if pr.get("eta_h") else ""
            warn = f" | LOG STALE {fmt_age(stale)}" if stale > 2 else ""
            out.append(f"  {j['id']} {fmt_age((NOW-st)/3600) if st else '?'}: {pr['n']}/{pr['m']}{eta}{warn} | {pr['line'][:80]}")
    return out


def stop(f, t_fresh, log, wait=True):
    pid = f["pid"]
    p = proc(pid)
    if not p or p["starttick"] != f["starttick"]:
        log(dict(action="skip", reason="pid gone or reused", **f)); return False
    t, kids = t_fresh
    if p["comm"] == "R" or runner_job(t, pid) or pid in ancestors(t, os.getpid()) or pid <= 1:
        log(dict(action="refuse", reason="safety rule", **f)); return False
    if not tree_trivial(t, kids, pid):
        log(dict(action="refuse", reason="non-trivial children", **f)); return False
    group = [q for q in t.values() if q["pgid"] == p["pgid"]]
    targets = [pid] + descendants(kids, pid)
    if p["pgid"] == pid and all(q["comm"] in TRIVIAL for q in group):
        os.killpg(pid, signal.SIGTERM); how = f"killpg {pid}"
    else:
        for x in reversed(targets):
            try: os.kill(x, signal.SIGTERM)
            except ProcessLookupError: pass
        how = f"kill {targets}"
    if not wait:
        log(dict(action="stopped", how=how + " (SIGTERM only, --no-wait)", **f)); return True
    time.sleep(3)
    left = [x for x in targets if (proc(x) or {}).get("starttick") == (t.get(x) or {}).get("starttick")]
    for x in left:
        try: os.kill(x, signal.SIGKILL)
        except ProcessLookupError: pass
    log(dict(action="stopped", how=how, sigkill=left, **f)); return True


def selftest():
    cases = [
        ("until ! pgrep -f \"collection_processing_build_zz\"; do sleep 60; done; echo go", "SELF_PGREP"),
        ("while true; do echo x > /tmp/zz_gone_dir_selftest/fifo; sleep 0.2; done", "GONE_PATH_LOOP"),
        ("until ! kill -0 999999999 2>/dev/null; do sleep 5; done", "DEAD_PID_WAIT"),
        ("while kill -0 999999999; do sleep 5; done", "DEAD_PID_WAIT"),
        ("until [ -f /nonexistent/optimizer/after.csv ]; do sleep 30; done", "STALE_FILE_WAIT"),
        ("until [ -f /etc/hostname ]; do sleep 30; done", None),
        ("for i in 1 2 3; do echo $i; done", None),
    ]
    class O: min_age = 0; file_wait_h = 0; codex_stale_h = 3
    fails = 0
    for cmd, want in cases:
        p = dict(pid=-1, comm="bash", state="S", ppid=1, pgid=-1, sid=-1, start=NOW - 7200, starttick=0,
                 argv=["bash", "-c", cmd], cmd="bash -c " + cmd)
        r = classify_loop(p, {}, {}, O, set())
        got = r[0] if r else None
        ok = got == want
        fails += not ok
        print(("ok  " if ok else "FAIL"), f"{want or '-':16} got {got or '-':16} | {cmd[:70]}")
    return fails


def digest(stopped, rep, out):
    """runner mode: one message only when something was stopped or a REPORT finding is new (class+pid+starttick)."""
    sf = os.path.join(STATE, "postclear_sweep_seen.json")
    seen = rjson(sf) or {}
    keys = {f"{f['cls']}|{f['pid']}|{f.get('starttick')}": f for f in rep}
    new = [f for k, f in keys.items() if k not in seen]
    cur = {k: seen.get(k, NOW) for k in keys}          # forget findings that disappeared, so a recurrence is new again
    try:
        json.dump(cur, open(sf + ".tmp", "w")); os.replace(sf + ".tmp", sf)
    except Exception:
        pass
    if not stopped and not new:
        return
    subj = f"PROCESS SWEEP: {len(stopped)} stopped, {len(new)} new report finding(s)" + \
           (" (" + ",".join(sorted(set(f['cls'] for f in new)))[:60] + ")" if new else "")
    body = "\n".join(out) + "\n\nNew findings: " + "; ".join(f"{f['cls']} pid {f['pid']}" for f in new) + \
           "\nDEV_APP is never stopped automatically: ask Owner. Log: " + os.path.join(STATE, "postclear_sweep.log")
    try:
        subprocess.run([sys.executable, os.path.join(SYNC, "agent_sync.py"), "send", "--from", "process-sweep", "--to",
                        os.environ.get("SWEEP_NOTIFY", C.COORDINATOR), "--kind", "alert", "--subject", subj,
                        "--body", body[:6000]], capture_output=True, text=True, timeout=20)
    except Exception as e:
        print(f"digest send failed: {e}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true"); ap.add_argument("--json", action="store_true")
    ap.add_argument("--selftest", action="store_true"); ap.add_argument("--no-status", action="store_true")
    ap.add_argument("--min-age", type=float, default=1.0); ap.add_argument("--file-wait-h", type=float, default=12.0)
    ap.add_argument("--codex-stale-h", type=float, default=3.0); ap.add_argument("--session")
    ap.add_argument("--log", default=os.path.join(STATE, "postclear_sweep.log")); ap.add_argument("--max-lines", type=int, default=25)
    ap.add_argument("--no-wait", action="store_true"); ap.add_argument("--quiet-clean", action="store_true")
    ap.add_argument("--digest", action="store_true")
    o = ap.parse_args()
    if o.selftest:
        return 1 if selftest() else 0
    mode = os.environ.get("POSTCLEAR_SWEEP", "on")
    if mode == "off":
        return 0
    if mode == "dry":
        o.apply = False
    os.makedirs(STATE, exist_ok=True)
    seenf = os.path.join(STATE, "progress_seen.json")
    seen = rjson(seenf) or {}
    F, sess = sweep(o)
    stat = [] if o.no_status else status(seen)
    try:
        json.dump(seen, open(seenf + ".tmp", "w")); os.replace(seenf + ".tmp", seenf)
    except Exception:
        pass
    def log(d):
        d = dict(utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), mode="apply" if o.apply else "dry", **d)
        with open(o.log, "a") as fh:
            fh.write(json.dumps(d, ensure_ascii=False) + "\n")
    if o.json:
        print(json.dumps(dict(session=sess, findings=F, status=stat), indent=1, ensure_ascii=False)); return 0
    auto = [f for f in F if f["auto"]]
    rep = [f for f in F if not f["auto"]]
    out = [f"PROCESS SWEEP (code, {time.strftime('%H:%M', time.gmtime())} UTC, session {(sess or '?')[:8]}, "
           f"{'APPLY' if o.apply else 'dry run'}): {len(auto)} auto-fixable, {len(rep)} report-only"]
    stopped = []
    for f in auto:
        if o.apply:
            done = stop(f, table(), log, wait=not o.no_wait)
            if done:
                stopped.append(f)
            out.append(f"  {'STOPPED' if done else 'KEPT'} {f['cls']} pid {f['pid']} {fmt_age(f['age_h'])}: {f['evidence']}")
        else:
            log(dict(action="would-stop", **f))
            out.append(f"  WOULD STOP {f['cls']} pid {f['pid']} {fmt_age(f['age_h'])}: {f['evidence']} | {f['cmd'][:70]}")
    for f in rep:
        a = f" {fmt_age(f['age_h'])}" if f.get("age_h") is not None else ""
        out.append(f"  REPORT {f['cls']} pid {f['pid']}{a}: {f['evidence']}" + (f" | {f.get('script') or f['cmd'][:60]}" if f['cls'] in ("DEV_APP", "STUCK_CODEX", "OLD_FOREIGN") else ""))
    if stat:
        out.append("LONG JOBS (progress line, ETA from N/M steps):")
        out += stat
    if o.digest:
        digest(stopped, rep, out)
    if o.quiet_clean and not F and not stat:
        return 0
    print("\n".join(out[: o.max_lines]) + (f"\n  ... {len(out) - o.max_lines} more (--json)" if len(out) > o.max_lines else ""))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:      # a hook helper must never break the session
        print(f"postclear_sweep.py error: {type(e).__name__}: {e}", file=sys.stderr); sys.exit(0)
