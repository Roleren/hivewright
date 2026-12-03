#!/usr/bin/env python3
"""jobstat.py - compact job status (<= 1.5 KB) from agent_sync state/jobs/*.json (read-only; never imports agent_sync).

Shows, most important first: running jobs (age, last log line <=100 chars, pipeline progress such as 'pipe_counts 31/117'),
queued/blocked chain heads (+N waiting behind), failures in the last 24 h. Long-lived services (running > 2 days,
e.g. discord-bridge, mem-guard) are folded into one line, EXCEPT (2026-12-02, postclear plan w68) jobs whose owner is
retired (env SWEEP_RETIRED, default codex-worker) or whose newest log is stale > 24 h: those stay visible (RETIRED-OWNER /
LOG STALE; known quiet-log services in SERVICES still fold). Dead pids are flagged DEAD. Logs read: the runner log plus the run_r.sh LOG argument and job_reaper --log;
progress = '[>] pipe_x N/M' or 'batch|chunk|wave|step|part N/M', with an ETA from postclear_sweep.progress().
FAILED-UNITS (ops_fixes_20261202): a job that exited 0 but whose logs report failed units (unit_failures.py) is listed under
FAILED too, e.g. rna-strand-rebuild-b1/b2-20261201 (29/31, 34/36 studies FAILED).
Usage: jobstat.py [--owner X] [--all-recent] [--job ID] [--hours 24] [--max-bytes 1500]
"""
import argparse, json, glob, os, re
from datetime import datetime, timezone

JOBS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "jobs")
NOW = datetime.now(timezone.utc)
PROG = re.compile(r"\[>\]\s+(pipe_\w+)\s+(\d+/\d+)|\b(batch|chunk|wave|step|part)\s+(\d+\s*/\s*\d+)", re.I)
SERVICES = re.compile(r"^(discord-bridge|claude-mem-guard|resource-publisher|presence-supervisor|progress-watch|ops-|"
                      r"hivemind-|host-mem-history|process-sweep)")   # known quiet-log services (same list as postclear_sweep)
RETIRED = set((os.environ.get("SWEEP_RETIRED") or "codex-worker").split(","))
try:                                    # ETA helper (read-only; same folder)
    import sys as _sys; _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from postclear_sweep import progress as _sweep_progress
except Exception:
    _sweep_progress = None
try:
    from unit_failures import failed_units as _failed_units
except Exception:
    _failed_units = None


def fu(d):
    """failed-unit summary for a done job, e.g. '29/31', or '' (never raises)"""
    if d.get("status") != "done" or _failed_units is None:
        return ""
    try:
        r = _failed_units(d)
    except Exception:
        return ""
    if not r.get("failed"):
        return ""
    return f"{r['failed']}/{r['failed'] + r['ok']}" if r.get("ok") is not None else str(r["failed"])


def ts(s):
    try: return datetime.fromisoformat(s)
    except Exception: return None


def age(t):
    if not t: return "?"
    s = (NOW - t).total_seconds()
    return f"{s/60:.0f}m" if s < 3600 else f"{s/3600:.1f}h" if s < 172800 else f"{s/86400:.0f}d"


def tail(path, n=8192):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); sz = f.tell(); f.seek(max(0, sz - n)); return f.read().decode("utf8", "replace").splitlines()
    except Exception: return []


def logs(d):
    """runner log + run_r.sh LOG argument + job_reaper --log (existing files only)."""
    out, a = [d.get("log", "")], d.get("argv") or []
    for k, x in enumerate(a):
        if (x.endswith("run_r.sh") or x == "--log") and k + 1 < len(a):
            out.append(a[k + 1])
    return [l for l in out if l and os.path.isfile(l)]


def log_age_h(d):
    ms = [os.path.getmtime(l) for l in logs(d)]
    return (NOW.timestamp() - max(ms)) / 3600 if ms else None


def lastline(d):
    prog, last, best_t = "", "", -1
    for lg in logs(d):
        lines = tail(lg)
        p = ""
        for l in reversed(lines):
            m = PROG.search(l)
            if m: p = f"{m[1]} {m[2]}" if m[1] else f"{m[3].lower()} {re.sub(r'\s', '', m[4])}"; break
        mt = os.path.getmtime(lg)
        if p and not prog: prog = p
        if mt > best_t or (p and lg != d.get("log")):
            l2 = next((re.sub(r"\s+", " ", l).strip() for l in reversed(lines) if l.strip()), "")
            if l2: last, best_t = l2, mt
    if prog and _sweep_progress and d.get("status") == "running":
        try:
            pr = _sweep_progress(d, {})
            if pr and pr.get("eta_h"):
                prog += f" ETA {pr['eta_h']*60:.0f}m" if pr["eta_h"] < 1.5 else f" ETA {pr['eta_h']:.1f}h"
        except Exception:
            pass
    return last[:100], prog


def alive(d):
    p = d.get("pid")
    return bool(p) and os.path.exists(f"/proc/{p}")


def line(d):
    last, prog = lastline(d)
    st = d["status"]
    when = d.get("started") if st == "running" else d.get("ended") or d.get("created")
    head = f"{d['id'][:48]} {age(ts(when))}"
    if st == "running" and not alive(d): head += " DEAD"
    if st == "failed": head += f" exit={d.get('exit_code')}"
    if st == "done" and d.get("_fu"): head += f" FAILED-UNITS {d['_fu']} (exit 0)"
    if st == "running":
        if d.get("owner") in RETIRED: head += " RETIRED-OWNER"
        la = log_age_h(d)
        if la is not None and la > 2 and not SERVICES.match(d["id"]): head += f" LOG STALE {la:.0f}h" if la < 48 else f" LOG STALE {la/24:.0f}d"
    if prog and prog.split()[0] in last: last = last.split("--", 1)[-1].strip()[:100]
    return head + (f" [{prog}]" if prog else "") + (f" | {last}" if last else "")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--owner"); a.add_argument("--all-recent", action="store_true"); a.add_argument("--job")
    a.add_argument("--hours", type=float, default=24); a.add_argument("--max-bytes", type=int, default=1500)
    a = a.parse_args()
    jobs = {}
    for f in glob.glob(os.path.join(JOBS, "*.json")):
        try:
            d = json.load(open(f))
            if d.get("id") and d.get("status") and (not a.owner or d.get("owner") == a.owner): jobs[d["id"]] = d
        except Exception: pass
    if a.job:
        d = jobs.get(a.job)
        if not d: print("no such job"); return
        print(line(d)); print("after:", d.get("after"), "owner:", d.get("owner"), "note:", (d.get("note") or "")[:150]); return
    out = []
    run = [d for d in jobs.values() if d["status"] == "running"]
    def rage(d): return (NOW - (ts(d.get("started")) or NOW)).total_seconds()
    def hidden_ok(d):                   # a > 2 day job may fold into "services" only when its owner is active and its log fresh
        la = log_age_h(d)
        return d.get("owner") not in RETIRED and (SERVICES.match(d["id"]) or not (la is not None and la > 24))
    svc = [d for d in run if rage(d) > 172800 and not a.all_recent and hidden_ok(d)]
    act = sorted([d for d in run if d not in svc], key=lambda d: (not lastline(d)[1], rage(d)))
    out.append(f"RUNNING {len(act)}" + (f" (+{len(svc)} services: {','.join(d['id'][:14] for d in svc[:6])})" if svc else ""))
    out += ["  " + line(d) for d in act]
    waiting = {i: d for i, d in jobs.items() if d["status"] in ("queued", "blocked")}
    heads, behind = [], {}
    for i, d in waiting.items():
        deps = [x for x in (d.get("after") or []) if x in waiting]
        if not deps: heads.append(d)
        else:
            r = i; seen = set()
            while r in waiting and r not in seen:
                seen.add(r); nd = [x for x in (waiting[r].get("after") or []) if x in waiting]
                if not nd: break
                r = nd[0]
            behind[r] = behind.get(r, 0) + 1
    # blocked heads are stale leftovers unless recent; show only queued heads and recent blocked
    heads = [d for d in heads if d["status"] == "queued" or (ts(d.get("ended") or d.get("created")) and (NOW - ts(d.get("ended") or d["created"])).total_seconds() < a.hours * 3600)]
    nblk = sum(1 for d in waiting.values() if d["status"] == "blocked") 
    out.append(f"QUEUED/HELD heads {len(heads)}")
    for d in sorted(heads, key=lambda d: d.get("created", ""))[:6]:
        out.append(f"  {d['id'][:48]} {d['status']} {age(ts(d.get('created')))} after={','.join((d.get('after') or [])[:2])[:40] or '-'}" + (f" +{behind[d['id']]} behind" if d["id"] in behind else ""))
    lim = (3600 * a.hours) if not a.all_recent else 7 * 86400
    recent = [d for d in jobs.values() if ts(d.get("ended")) and (NOW - ts(d["ended"])).total_seconds() < lim]
    for d in recent:
        if d["status"] == "done": d["_fu"] = fu(d)
    fails = sorted([d for d in recent if d["status"] == "failed" or d.get("_fu")], key=lambda d: d["ended"], reverse=True)
    out.append(f"FAILED {a.hours:.0f}h: {len(fails)}")
    out += ["  " + line(d) for d in fails[:4]]
    if a.all_recent:
        rec = sorted([d for d in jobs.values() if d["status"] in ("done", "cancelled") and ts(d.get("ended")) and (NOW - ts(d["ended"])).total_seconds() < a.hours * 3600],
                     key=lambda d: d["ended"], reverse=True)
        out.append(f"DONE/CANCELLED {a.hours:.0f}h: {len(rec)}"); out += ["  " + line(d) for d in rec[:8]]
        text = "\n".join(out)
    else:
        text = "\n".join(out)
        while len(text.encode()) > a.max_bytes and len(out) > 3:  # trim lowest-importance (last) lines
            out.pop(); text = "\n".join(out) + "\n  ..."
    print(text)


if __name__ == "__main__":
    main()
