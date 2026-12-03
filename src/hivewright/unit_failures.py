#!/usr/bin/env python3
"""unit_failures.py - does a runner job that exited 0 contain FAILED units? (ops_fixes_20261202)

Why: rna-strand-rebuild-b1/b2-20261201 exited 0 (the R loop caught every per-study error) and reconcile.py closed their
board rows as done although 29/31 and 34/36 studies had FAILED. Exit code 0 is not success for a job that loops over units.

Read-only. Logs read: the runner log, the run_r.sh LOG argument, job_reaper --log, any argv entry ending in .log, and the
progress-watch file (watch.file "PATH@15m"); also PROGRESS_<x>.log next to a run_r.sh LOG (rebuild_strand.R convention).
Rules, in order:
  1. an explicit summary line "[units] ok=N failed=M" (last one wins) is authoritative;
  2. otherwise count unique lines with an upper-case unit failure marker: "FAILED <unit>", "FAILED: <unit>",
     "INCOMPLETE <unit>", "ERROR <unit>: ..." (not "FAILED 0", "failed=0", "0 FAILED", nor lower-case 'failed').
Lines are de-duplicated across files (a say() helper writes the same line to two logs). Lines that start with an ISO
time stamp older than the job's start are ignored (logs reused across reruns, e.g. te-strand-refresh-20261201).
Usage: unit_failures.py JOB_ID [...]   (prints one line per job with failed units; exit 0)
"""
import glob, json, os, re, sys
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
JOBS = os.path.join(C.STATE_DIR, "jobs")
UNITS = re.compile(r"\[units\][^\n]*?\bok=(\d+)[^\n]*?\bfailed=(\d+)")
FAIL = re.compile(r"(?<![\w-])(FAILED|INCOMPLETE)(?::)?\s+(?!0\b)(?![-=:(])([A-Za-z][\w.:/-]*)")
ERRU = re.compile(r"(?<![\w-])ERROR\s+([A-Za-z][\w.-]*):")
OKU = re.compile(r"(?<![\w-])(done|COMPLETE)\s+([A-Za-z][\w.-]*)\s*$")
MAXB = 4 * 1024 * 1024
STAMP = re.compile(r"^\[?(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)")


def _started(job):
    try:
        d = datetime.fromisoformat(str(job.get("started")).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _before(line, t0):
    """True if the line carries a leading UTC time stamp older than t0 (stamps without zone are read as UTC)"""
    m = STAMP.match(line)
    if not m or not t0:
        return False
    try:
        return datetime.fromisoformat(m.group(1) + "T" + m.group(2)).replace(tzinfo=timezone.utc) < t0
    except Exception:
        return False


def _tail(path, n=MAXB):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); sz = f.tell(); f.seek(max(0, sz - n))
            return f.read().decode("utf8", "replace").splitlines()
    except Exception:
        return []


def log_paths(job):
    a = job.get("argv") or []
    out = [job.get("log", "")]
    for k, x in enumerate(a):
        if (str(x).endswith("run_r.sh") or x == "--log") and k + 1 < len(a):
            out.append(a[k + 1])
            lg = a[k + 1]
            out.append(os.path.join(os.path.dirname(lg), "PROGRESS_" + os.path.basename(lg)))
        elif str(x).endswith(".log"):
            out.append(x)
    wf = ((job.get("watch") or {}).get("file") or "").split("@")[0]
    if wf:
        out.append(wf)
    seen, res = set(), []
    for p in out:
        if p and p not in seen and os.path.isfile(p):
            seen.add(p); res.append(p)
    return res


def failed_units(job):
    """-> dict(failed=int, ok=int|None, units=[names], source='summary'|'markers'|None) for this job's logs"""
    lines, seen, t0 = [], set(), _started(job)
    for p in log_paths(job):
        for l in _tail(p):
            s = l.strip()
            if s and s not in seen and not _before(s, t0):
                seen.add(s); lines.append(s)
    summ = None
    for l in lines:
        m = UNITS.search(l)
        if m:
            summ = (int(m.group(1)), int(m.group(2)))
    if summ:
        return {"failed": summ[1], "ok": summ[0], "units": [], "source": "summary"}
    bad, ok = [], set()
    for l in lines:
        m = FAIL.search(l)
        if m and m.group(2) not in bad:
            bad.append(m.group(2)); continue
        m = ERRU.search(l)
        if m and m.group(1) not in bad:
            bad.append(m.group(1)); continue
        m = OKU.search(l)
        if m:
            ok.add(m.group(2))
    return {"failed": len(bad), "ok": len(ok - set(bad)) if ok else None, "units": bad, "source": "markers" if bad else None}


def describe(job_id, r):
    tot = f"/{r['failed'] + r['ok']}" if r.get("ok") is not None else ""
    ex = (" e.g. " + ",".join(r["units"][:3])) if r.get("units") else ""
    return f"job {job_id} exited 0 but {r['failed']}{tot} unit(s) FAILED{ex}"


def main():
    for i in sys.argv[1:]:
        try:
            j = json.load(open(os.path.join(JOBS, i + ".json")))
        except Exception:
            print(f"{i}: no job record"); continue
        r = failed_units(j)
        print(f"{i} [{j.get('status')}]: " + (describe(i, r) if r["failed"] else "no failed units"))


if __name__ == "__main__":
    main()
