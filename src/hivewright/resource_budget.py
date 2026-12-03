#!/usr/bin/env python3
"""Shared memory/CPU budget for all users and agents on this server (stdlib only).

Every container on the host sees the same /proc/meminfo (host memory) but only its own processes. So each container
publishes its own process snapshot, and big jobs reserve capacity with claims checked against a per-group share.
See README.md next to this file. Data directory: [budget].dir in hivewright.toml, or $RB_DIR.

  status [--write]                      host view: free memory, per-container usage, claims vs shares
  check  --mem GB [--owner G]           exit 0 if a claim of GB could be granted now (3 if not)
  claim  --owner G --agent A --mem GB [--cpus N] [--hours H] [--job J] [--note T] [--wait] [--pid P] [--burst]
  heartbeat ID | release ID | list
  run    --owner G --agent A --mem GB [...] -- CMD ...   wait for a grant, run CMD, heartbeat, release on exit
  publish [--loop SECONDS] [--detail-file PATH] [--agent-sync-state DIR]   snapshot this container's processes
"""
import argparse, json, os, socket, subprocess, sys, time, uuid, signal, datetime, re

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hw_config as C  # noqa: E402
DIR = C.path("budget", "dir", os.path.join(C.STATE_DIR, "resources"), "RB_DIR")   # shared by all users: make it world-writable
CLAIMS, USAGE, ARCHIVE = (os.path.join(DIR, d) for d in ("claims", "usage", "archive"))
POLICY = os.path.join(DIR, "policy.json")
HOST = socket.gethostname()
GB = 1024 ** 3
STALE_SECONDS = 15 * 60          # a claim without heartbeat for this long is expired
USAGE_STALE_SECONDS = 10 * 60    # a published usage file older than this is shown as stale


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(t=None):
    return (t or now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def atomic_write(path, text):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o664)
    except OSError:
        pass


def meminfo():
    d = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            d[k] = int(v.split()[0]) * 1024
    return {"total_gb": d["MemTotal"] / GB, "available_gb": d["MemAvailable"] / GB,
            "shmem_gb": d.get("Shmem", 0) / GB}


def load_policy():
    if not os.path.exists(POLICY):
        sys.exit(f"policy file missing: {POLICY}")
    with open(POLICY) as f:
        return json.load(f)


def capacity(policy):
    m = meminfo()
    usable = m["total_gb"] - policy["reserve_gb"]
    shares = {g: usable * p / 100.0 for g, p in policy["shares_percent"].items()}
    return m, usable, shares


# ---------------------------------------------------------------- claims
def read_claims(expire=True):
    out = []
    for fn in sorted(os.listdir(CLAIMS)):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(CLAIMS, fn)
        try:
            with open(p) as f:
                c = json.load(f)
        except (OSError, ValueError):
            continue
        age = (now() - parse_iso(c["heartbeat"])).total_seconds()
        dead_local = c.get("container") == HOST and c.get("pid") and not pid_alive(c["pid"])
        if expire and (age > STALE_SECONDS or dead_local):
            c["expired"] = iso()
            c["expired_reason"] = "pid gone" if dead_local else f"no heartbeat for {int(age)} s"
            try:   # only the owner (or anyone, when the claim file is group-writable) can move it
                atomic_write(os.path.join(ARCHIVE, fn), json.dumps(c, indent=1))
                os.remove(p)
                continue
            except OSError:
                pass   # cannot remove someone else's file: it is ignored below but stays visible
            c["ignored_stale"] = True
        out.append(c)
    return out


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError):
        return False


def committed(claims, owner=None):
    act = [c for c in claims if not c.get("ignored_stale")]
    if owner:
        act = [c for c in act if c["owner"] == owner]
    return sum(c["mem_gb"] for c in act), sum(c.get("cpus", 0) for c in act)


def admission(policy, owner, mem, burst):
    """Return (ok, reason). Guaranteed share first; burst beyond the share only if the host has room."""
    m, usable, shares = capacity(policy)
    claims = read_claims()
    if owner not in shares:
        return False, f"unknown owner group '{owner}' (groups: {', '.join(shares)}; edit policy.json)"
    tot, _ = committed(claims)
    own, _ = committed(claims, owner)
    live_room = m["available_gb"] - policy["reserve_gb"]
    if mem > live_room:
        return False, (f"host has {m['available_gb']:.0f} GB available, reserve {policy['reserve_gb']} GB -> "
                       f"only {max(live_room, 0):.0f} GB can be claimed right now")
    if own + mem <= shares[owner]:
        return True, f"within {owner} share ({own + mem:.0f}/{shares[owner]:.0f} GB)"
    if tot + mem <= usable and (burst or policy.get("allow_burst", True)):
        return True, (f"burst: {owner} share {shares[owner]:.0f} GB exceeded ({own + mem:.0f} GB) but host has room; "
                      f"yield if another group needs its share")
    return False, f"{owner} share {shares[owner]:.0f} GB would be exceeded ({own + mem:.0f} GB) and no spare capacity"


def write_claim(a, burst_reason):
    cid = f"{now().strftime('%Y%m%dT%H%M%SZ')}-{a.owner}-{uuid.uuid4().hex[:6]}"
    c = {"id": cid, "owner": a.owner, "agent": a.agent, "container": HOST, "user": os.environ.get("USER", ""),
         "job": a.job or "", "mem_gb": float(a.mem), "cpus": float(a.cpus or 0), "pid": a.pid or None,
         "expected_hours": a.hours, "note": a.note or "", "created": iso(), "heartbeat": iso(),
         "burst": burst_reason.startswith("burst"), "grant": burst_reason}
    atomic_write(os.path.join(CLAIMS, cid + ".json"), json.dumps(c, indent=1))
    return c


def cmd_claim(a, quiet=False):
    policy = load_policy()
    while True:
        ok, why = admission(policy, a.owner, a.mem, a.burst)
        if ok:
            c = write_claim(a, why)
            if not quiet:
                print(c["id"]); print(f"granted: {why}", file=sys.stderr)
            return c
        if not a.wait:
            print(f"denied: {why}", file=sys.stderr); sys.exit(3)
        print(f"waiting: {why}", file=sys.stderr); time.sleep(60)


def claim_path(cid):
    return os.path.join(CLAIMS, cid + ".json")


def cmd_heartbeat(a):
    p = claim_path(a.id)
    with open(p) as f:
        c = json.load(f)
    c["heartbeat"] = iso()
    atomic_write(p, json.dumps(c, indent=1))


def cmd_release(a):
    p = claim_path(a.id)
    if not os.path.exists(p):
        sys.exit(f"no such claim: {a.id}")
    with open(p) as f:
        c = json.load(f)
    c["released"] = iso()
    atomic_write(os.path.join(ARCHIVE, a.id + ".json"), json.dumps(c, indent=1))
    os.remove(p)


def cmd_check(a):
    ok, why = admission(load_policy(), a.owner, a.mem, True)
    print(("ok: " if ok else "no: ") + why)
    sys.exit(0 if ok else 3)


def cmd_run(a):
    a.pid = None
    c = cmd_claim(a, quiet=True)
    print(f"[resource_budget] claim {c['id']} granted: {c['grant']}", file=sys.stderr)
    env = dict(os.environ, RB_CLAIM=c["id"], RB_OWNER=a.owner, RB_AGENT=a.agent, RB_JOB=a.job or "")
    proc = subprocess.Popen(a.cmd, env=env)
    c["pid"] = proc.pid
    atomic_write(claim_path(c["id"]), json.dumps(c, indent=1))
    def forward(sig, _):
        proc.send_signal(sig)
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, forward)
    try:
        while proc.poll() is None:
            for _ in range(60):
                if proc.poll() is not None:
                    break
                time.sleep(5)
            if proc.poll() is None and os.path.exists(claim_path(c["id"])):
                cmd_heartbeat(argparse.Namespace(id=c["id"]))
    finally:
        if os.path.exists(claim_path(c["id"])):
            cmd_release(argparse.Namespace(id=c["id"]))
    sys.exit(proc.returncode)


def cmd_list(a):
    cl = read_claims()
    if not cl:
        print("no active claims"); return
    for c in cl:
        st = " STALE(ignored)" if c.get("ignored_stale") else ""
        print(f"{c['id']}  {c['owner']}/{c['agent']}  {c['mem_gb']:.0f} GB {c.get('cpus', 0):.0f} cpu  "
              f"{c['container']}  job={c.get('job','')}  hb={c['heartbeat']}{st}  {c.get('note','')}")


# ---------------------------------------------------------------- publishing
def proc_table():
    page = os.sysconf("SC_PAGE_SIZE"); hz = os.sysconf("SC_CLK_TCK")
    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    rows = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as f:
                st = f.read()
            rp = st.rfind(")"); fields = st[rp + 2:].split()
            ppid, sid = int(fields[1]), int(fields[3])
            utime, stime, start = int(fields[11]), int(fields[12]), int(fields[19])
            with open(f"/proc/{pid}/statm") as f:
                rss = int(f.read().split()[1]) * page
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
            env = {}
            try:
                with open(f"/proc/{pid}/environ", "rb") as f:
                    for kv in f.read().split(b"\0"):
                        if kv.startswith(b"RB_"):
                            k, _, v = kv.decode(errors="replace").partition("=")
                            env[k] = v
            except OSError:
                pass
            el = max(uptime - start / hz, 1)
            rows.append({"pid": int(pid), "ppid": ppid, "sid": sid, "rss_gb": rss / GB,
                         "cpu_pct": 100.0 * (utime + stime) / hz / el, "cmd": cmd or st[st.find("(") + 1:rp],
                         "rb": env})
        except (OSError, ValueError, IndexError):
            continue
    return rows


def agent_sync_sids(state_dir):
    """Map session id -> (job id, owner) from an agent_sync job runner state directory (jobs run with setsid)."""
    out = {}
    jd = os.path.join(state_dir, "jobs")
    if not os.path.isdir(jd):
        return out
    for fn in os.listdir(jd):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(jd, fn)) as f:
                    j = json.load(f)
                if j.get("pid") and j.get("status") == "running":
                    out[int(j["pid"])] = (j.get("id", fn[:-5]), j.get("owner", ""))
            except (OSError, ValueError, TypeError):
                continue
    return out


def shm_segments():
    out = []
    try:
        with open("/proc/sysvipc/shm") as f:
            next(f)
            for line in f:
                x = line.split()
                out.append({"shmid": int(x[1]), "size_gb": int(x[3]) / GB, "nattch": int(x[6])})
    except (OSError, StopIteration, IndexError, ValueError):
        pass
    return out


def attribute(rows, sids):
    """Give each process the label of the nearest ancestor that carries RB_* env or belongs to a job session
    (callr/fastp children run in their own sessions, so the session id alone misses them)."""
    by = {r["pid"]: r for r in rows}
    for r in rows:
        cur, hops = r, 0
        while cur and hops < 30:
            if cur["rb"].get("RB_CLAIM") or cur["sid"] in sids:
                r["anc"] = cur; break
            cur = by.get(cur["ppid"]); hops += 1


def label(r, sids):
    a = r.get("anc")
    if a is not None and a is not r:
        return label(a, sids)
    if r["rb"].get("RB_CLAIM"):
        return f"{r['rb'].get('RB_OWNER','?')}/{r['rb'].get('RB_AGENT','?')}:{r['rb'].get('RB_JOB') or r['rb']['RB_CLAIM']}"
    if r["sid"] in sids:
        j, o = sids[r["sid"]]
        return f"{o}:{j}"
    c = r["cmd"]
    if "rsession" in c:
        return "rstudio-session"
    m = re.search(r"--file=(\S+)|-f (\S+)|python3? (\S+\.py)", c)
    return "proc:" + os.path.basename(next(g for g in m.groups() if g)) if m else "proc:" + os.path.basename(c.split()[0] if c else "?")


def heartbeat_local_pid_claims():
    """Claims bound to a live pid in this container are kept alive by the publisher (jobs need not heartbeat)."""
    for fn in os.listdir(CLAIMS):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(CLAIMS, fn)
        try:
            with open(p) as f:
                c = json.load(f)
            if c.get("container") == HOST and c.get("pid") and pid_alive(c["pid"]):
                c["heartbeat"] = iso(); atomic_write(p, json.dumps(c, indent=1))
        except (OSError, ValueError):
            continue


def cmd_publish(a):
    while True:
        heartbeat_local_pid_claims()
        rows = proc_table()
        sids = agent_sync_sids(a.agent_sync_state) if a.agent_sync_state else {}
        attribute(rows, sids)
        groups = {}
        for r in rows:
            g = groups.setdefault(label(r, sids), {"rss_gb": 0.0, "cpu_pct": 0.0, "n": 0})
            g["rss_gb"] += r["rss_gb"]; g["cpu_pct"] += r["cpu_pct"]; g["n"] += 1
        shm = shm_segments()
        m = meminfo()
        snap = {"container": HOST, "published": iso(), "host": m,
                "container_rss_gb": sum(r["rss_gb"] for r in rows), "processes": len(rows),
                "shm_gb": sum(s["size_gb"] for s in shm), "shm_unattached_gb": sum(s["size_gb"] for s in shm if s["nattch"] == 0),
                "groups": dict(sorted(groups.items(), key=lambda kv: -kv[1]["rss_gb"])),
                "owner_hint": os.environ.get("RB_DEFAULT_OWNER", "")}
        atomic_write(os.path.join(USAGE, HOST + ".json"), json.dumps(snap, indent=1))
        if a.detail_file:
            lines = [f"# Resource usage in container {HOST} (detailed)", "",
                     f"Updated {snap['published']} by resource_budget.py publish. Host: {m['available_gb']:.0f} of "
                     f"{m['total_gb']:.0f} GB available. This container: {snap['container_rss_gb']:.0f} GB RSS in "
                     f"{len(rows)} processes; SysV shared memory {snap['shm_gb']:.0f} GB ({snap['shm_unattached_gb']:.0f} GB unattached).",
                     "", "## By job / group", "", "| group | GB RSS | CPU % (avg since start) | processes |", "| --- | ---: | ---: | ---: |"]
            for k, g in snap["groups"].items():
                if g["rss_gb"] >= 0.05:
                    lines.append(f"| {k} | {g['rss_gb']:.1f} | {g['cpu_pct']:.0f} | {g['n']} |")
            lines += ["", "## Largest processes", "", "| pid | sid | GB RSS | group | command |", "| ---: | ---: | ---: | --- | --- |"]
            for r in sorted(rows, key=lambda r: -r["rss_gb"])[:40]:
                lines.append(f"| {r['pid']} | {r['sid']} | {r['rss_gb']:.1f} | {label(r, sids)} | `{r['cmd'][:110]}` |")
            if shm:
                lines += ["", "## Shared memory segments (SysV, e.g. preloaded indices)", "", "| shmid | GB | attached |", "| ---: | ---: | ---: |"]
                lines += [f"| {s['shmid']} | {s['size_gb']:.1f} | {s['nattch']} |" for s in sorted(shm, key=lambda s: -s['size_gb']) if s["size_gb"] > 0.1]
            atomic_write(a.detail_file, "\n".join(lines) + "\n")
        if a.write_status:
            cmd_status(argparse.Namespace(write=True), quiet=True)
        if not a.loop:
            return
        time.sleep(a.loop)


# ---------------------------------------------------------------- status
def cmd_status(a, quiet=False):
    policy = load_policy()
    m, usable, shares = capacity(policy)
    claims = read_claims()
    usage = []
    for fn in sorted(os.listdir(USAGE)):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(USAGE, fn)) as f:
                    usage.append(json.load(f))
            except (OSError, ValueError):
                pass
    L = [f"# Server resource status", "",
         f"Generated {iso()} (resource_budget.py status). Host memory: **{m['available_gb']:.0f} GB available** of "
         f"{m['total_gb']:.0f} GB; reserve kept free {policy['reserve_gb']} GB; claimable capacity {usable:.0f} GB.",
         f"Load average: {open('/proc/loadavg').read().split()[0]} on {os.cpu_count()} CPUs.", "",
         "## Shares and claims", "", "| group | share % | share GB | claimed GB | claimed CPUs | claims |", "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for g, p in policy["shares_percent"].items():
        gm, gc = committed(claims, g)
        L.append(f"| {g} | {p} | {shares[g]:.0f} | {gm:.0f} | {gc:.0f} | {sum(1 for c in claims if c['owner'] == g)} |")
    tot, totc = committed(claims)
    L.append(f"| **total** | | {usable:.0f} | {tot:.0f} | {totc:.0f} | {len(claims)} |")
    if claims:
        L += ["", "| claim | owner/agent | GB | CPUs | container | job | heartbeat | note |", "| --- | --- | ---: | ---: | --- | --- | --- | --- |"]
        for c in claims:
            L.append(f"| {c['id']} | {c['owner']}/{c['agent']} | {c['mem_gb']:.0f} | {c.get('cpus', 0):.0f} | {c['container']} | "
                     f"{c.get('job','')} | {c['heartbeat']}{' STALE' if c.get('ignored_stale') else ''} | {c.get('note','')[:60]} |")
    L += ["", "## Published container usage", "", "| container | owner hint | published | GB RSS | processes | shm GB (unattached) | top groups |",
          "| --- | --- | --- | ---: | ---: | --- | --- |"]
    for u in usage:
        age = (now() - parse_iso(u["published"])).total_seconds()
        top = "; ".join(f"{k} {g['rss_gb']:.0f}" for k, g in list(u["groups"].items())[:3])
        L.append(f"| {u['container']} | {u.get('owner_hint','')} | {u['published']}{' (stale)' if age > USAGE_STALE_SECONDS else ''} | "
                 f"{u['container_rss_gb']:.0f} | {u['processes']} | {u['shm_gb']:.0f} ({u['shm_unattached_gb']:.0f}) | {top} |")
    unseen = m["total_gb"] - m["available_gb"] - sum(u["container_rss_gb"] + u["shm_gb"] for u in usage
                                                     if (now() - parse_iso(u["published"])).total_seconds() <= USAGE_STALE_SECONDS)
    L += ["", f"Memory in use but not published by any container (other containers, kernel, page cache): ~{max(unseen, 0):.0f} GB."]
    text = "\n".join(L) + "\n"
    if getattr(a, "write", False):
        atomic_write(os.path.join(DIR, "STATUS.md"), text)
    if not quiet:
        print(text)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="action", required=True)
    s = sub.add_parser("status"); s.add_argument("--write", action="store_true")
    s = sub.add_parser("check"); s.add_argument("--mem", type=float, required=True); s.add_argument("--owner", default="other")
    for name in ("claim", "run"):
        s = sub.add_parser(name)
        s.add_argument("--owner", required=True); s.add_argument("--agent", required=True)
        s.add_argument("--mem", type=float, required=True); s.add_argument("--cpus", type=float, default=0)
        s.add_argument("--hours", type=float, default=None); s.add_argument("--job", default="")
        s.add_argument("--note", default=""); s.add_argument("--burst", action="store_true")
        s.add_argument("--wait", action="store_true", default=(name == "run"))
        if name == "claim":
            s.add_argument("--pid", type=int, default=None)
        else:
            s.add_argument("command", nargs=argparse.REMAINDER)
    for name in ("heartbeat", "release"):
        s = sub.add_parser(name); s.add_argument("id")
    sub.add_parser("list")
    s = sub.add_parser("publish"); s.add_argument("--loop", type=int, default=0)
    s.add_argument("--detail-file", default=None); s.add_argument("--agent-sync-state", default=None)
    s.add_argument("--write-status", action="store_true")
    a = p.parse_args()
    for d in (CLAIMS, USAGE, ARCHIVE):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass
    if not os.path.exists(POLICY):
        print("no policy.json in %s: copy examples/budget_policy.example.json there first" % DIR, file=sys.stderr)
    if a.action == "run":
        a.cmd = [x for x in a.command if x != "--"] if a.command else []
        if not a.cmd:
            sys.exit("run: give a command after --")
    {"status": cmd_status, "check": cmd_check, "claim": cmd_claim, "heartbeat": cmd_heartbeat, "release": cmd_release,
     "list": cmd_list, "run": cmd_run, "publish": cmd_publish}[a.action](a)


if __name__ == "__main__":
    main()
