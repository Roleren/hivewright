#!/usr/bin/env python3
"""reconcile.py - board reconciler: keep ops.py rows in step with what actually runs (no LLM, no tokens).

Process review 2026-12-01, action 1: 19 of 23 "running" rows were stale; 11 sub-agent rows stayed "running" after the
hand-back. Compares every RUNNING ops.py row with (a) the job store state/jobs/*.json and (b) the sub-agent records
~/.claude/projects/<project>/<session>/subagents/agent-<id>.meta.json ("finished": true after the hand-back).

Links of a row, strongest first:
  explicit   row.ref = "job:<job id>" | "agent:<sub-agent id>" | "ct:<claude_task id>" (comma list;
             `ops.py add-task ... --ref job:X`, or `ops.py task set ID ref=agent:abc`)
  same id    a job whose id is the row id
  auto-link  a sub-agent whose description matches the row title (stored as "agent?:<id>" with --apply; a guess, so
             its hand-back is flagged HANDBACK and never closes the row by itself)
  inferred   job ids named in the row's title / next text (never auto-closed: flagged only)

Actions with --apply (without it: report only):
  CLOSE   explicit / same-id link and every linked job is done or every linked sub-agent handed back
          -> ops.py done "<old note>; auto-closed: <why>"
  LINK    auto-link found -> row.ref set
Flags (never changed automatically): FAILED (a linked job failed / was cancelled), FAILED-UNITS (a linked job exited 0
but its logs report failed units, unit_failures.py; ops_fixes_20261202: rna-strand-rebuild-b1/b2 were closed as done with
29/31 and 34/36 studies FAILED; such a row is never auto-closed, and a done job of mine from the last 24 h with failed
units is flagged even when its row is already closed or missing), ENDED (inferred job done: close or
update the row), STALE (no link, no change for --stale-h hours; sub-agent/task rows: half of that), NOROW (a running
job of mine that no open row names), ASK (waiting items older than 48 h: re-ask once or decide), WATCHER (the
progress-watch service or the job runner has no fresh heartbeat: the presence check of progress_watch_plan step 4).

Usage: reconcile.py [--apply] [--brief] [--stale-h 12] [--json]
  --brief  <= 6 lines, nothing when all is in step (tick.py prints this)      state: ops_state/reconcile.json
  agents   list live and recently finished sub-agents + headless tasks (handoff.py uses the same function)
"""
import argparse, glob, json, os, re, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, D)
import ops  # noqa: E402
try:
    import unit_failures  # noqa: E402  (read-only log scan; ops_fixes_20261202)
except Exception:                                          # never let a helper import break the board tick
    unit_failures = None

JOBS = os.path.join(C.STATE_DIR, "jobs")
PROJECTS = os.path.expanduser("~/.claude/projects")
SERVICE = re.compile(r"^(claude-mem-guard|host-mem-history|discord-bridge|codex-worker-worker|progress-watch|"
                     r"(ops|presence|resource|hivemind)-.*|gate-.*)$")
LIVE = ("running", "queued", "held", "blocked")
WORD = re.compile(r"[a-z0-9]{4,}")


def ts(s):
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def hours(since, now):
    d = ts(since)
    return (now - d).total_seconds() / 3600 if d else 0.0


def jobs():
    out = {}
    for f in glob.glob(os.path.join(JOBS, "*.json")):
        try:
            j = json.load(open(f))
        except Exception:
            continue
        if j.get("id"):
            out[j["id"]] = j
    return out


def agents(max_age_h=72):
    """sub-agent records of the last max_age_h hours -> {id: {desc, finished, started, last, path, prompt, depth}}"""
    out, now = {}, time.time()
    for m in glob.glob(os.path.join(PROJECTS, "*", "*", "subagents", "agent-*.meta.json")):
        tr = m[:-len(".meta.json")] + ".jsonl"
        try:
            last = os.path.getmtime(tr) if os.path.exists(tr) else os.path.getmtime(m)
            if now - last > max_age_h * 3600:
                continue
            meta = json.load(open(m))
        except Exception:
            continue
        aid = os.path.basename(m)[len("agent-"):-len(".meta.json")]
        prompt, started = "", None
        try:
            with open(tr, encoding="utf8", errors="replace") as fh:
                first = json.loads(fh.readline())
            c = first.get("message", {}).get("content", "")
            prompt = c if isinstance(c, str) else " ".join(x.get("text", "") for x in c if isinstance(x, dict))
            started = first.get("timestamp")
        except Exception:
            pass
        out[aid] = {"desc": meta.get("description", ""), "finished": bool(meta.get("finished")), "last": last,
                    "started": started, "path": tr, "prompt": " ".join(prompt.split()), "depth": meta.get("spawnDepth", 1),
                    "parent": meta.get("parentAgentId", "")}
    return out


def headless(js):
    """claude_task.sh / codex_task.sh jobs that are live -> [(job id, status, task id, prompt file)]"""
    out = []
    for i, j in sorted(js.items()):
        av = j.get("argv") or []
        k = next((n for n, a in enumerate(av) if a.endswith(("claude_task.sh", "codex_task.sh"))), None)
        if k is not None and j.get("status") in LIVE and len(av) > k + 2:
            out.append((i, j["status"], av[k + 1], av[k + 2]))
    return out


def words(s):
    return set(WORD.findall(s.lower()))


def links(t, js, ags):
    """-> (explicit job ids, explicit agent ids, inferred job ids, auto-linked agent ids)"""
    ej, ea, inf, soft = [], [], [], []
    for r in [x.strip() for x in (t.ref or "").split(",") if x.strip()]:
        kind, _, val = r.partition(":")
        if kind in ("job", "ct") and val:
            ej.append(val if val in js or kind == "job" else ("ct-" + val if "ct-" + val in js else val))
        elif kind in ("agent", "agent?") and val:
            (ea if kind == "agent" else soft).append(next((a for a in ags if a.startswith(val) or val.startswith(a)), val))
    if t.id in js and t.id not in ej:
        ej.append(t.id)
    for tok in set(re.findall(r"[A-Za-z0-9][\w.-]{4,}", f"{t.title} {t.next}")):
        tok = tok.rstrip(".,;:)")
        if tok in js and tok not in ej and tok != t.id:
            inf.append(tok)
    return ej, ea, sorted(inf), soft


def autolink(t, ags, taken):
    """a sub-agent whose description matches the row title (>= 60% of the description's words, unique) -> id or None"""
    tw = words(t.title + " " + t.id.replace("-", " "))
    best = []
    for aid, a in ags.items():
        dw = words(a["desc"])
        if aid in taken or len(dw) < 2 or a["depth"] != 1:
            continue
        s = len(dw & tw) / len(dw)
        if s >= 0.6:
            best.append((s, aid))
    best.sort(reverse=True)
    if best and (len(best) == 1 or best[0][0] > best[1][0]):
        return best[0][1]
    return None


_FU = {}


def fu(js, i):
    """failed units of job i (cached per run); None when the helper is missing or nothing failed"""
    if i not in _FU:
        r = None
        if unit_failures is not None and i in js:
            try:
                r = unit_failures.failed_units(js[i])
                r = r if r.get("failed") else None
            except Exception:
                r = None
        _FU[i] = r
    return _FU[i]


def fu_text(js, ids):
    return "; ".join(unit_failures.describe(i, fu(js, i)) for i in ids)[:240]


def run(apply=False, stale_h=12.0, now=None):
    now = now or datetime.now(timezone.utc)
    js, ags = jobs(), agents()
    res = {"time": now.strftime("%Y-%m-%dT%H:%MZ"), "closed": [], "linked": [], "flags": [], "norow": [], "ask": 0}
    with ops.locked():
        tasks = ops.load("tasks")
        open_rows = [t for t in tasks if t.status != "done"]
        named, taken, changed = set(), set(), False
        flagged_fu = set()
        for t in open_rows:
            for a in (t.ref or "").split(","):
                if a.strip().startswith(("agent:", "agent?:")):
                    taken.add(a.strip().split(":", 1)[1])
        for t in open_rows:
            ej, ea, inf, soft = links(t, js, ags)
            named.update(ej + inf)
            if t.status != "running":
                continue
            if not ej and not ea and not soft and (t.owner or "") in ("subagent", "claude-task", "codex", C.CODEX_LABEL):
                aid = autolink(t, ags, taken)
                if aid:
                    soft = [aid]; taken.add(aid)
                    res["linked"].append(f"{t.id} -> agent?:{aid[:8]} ({ags[aid]['desc'][:50]})")
                    if apply:
                        t.ref = ",".join(x for x in [t.ref, f"agent?:{aid}"] if x); changed = True
            jst = [(i, js[i].get("status", "?")) for i in ej if i in js]
            ast = [(a, ags[a]["finished"]) for a in ea if a in ags]
            why = None
            if any(s in ("failed", "cancelled") for _, s in jst) and not any(s in LIVE for _, s in jst):
                res["flags"].append(f"FAILED {t.id}: job " + ", ".join(f"{i} {s}" for i, s in jst if s in ("failed", "cancelled")))
                continue
            if (jst or ast) and all(s == "done" for _, s in jst) and all(f for _, f in ast) \
                    and len(jst) == len(ej) and len(ast) == len(ea):
                bad = [i for i, _ in jst if fu(js, i)]
                if bad:                                    # exit 0 is not success for a job that loops over units
                    res["flags"].insert(0, f"FAILED-UNITS {t.id}: " + fu_text(js, bad) + ": not closed; fix + rerun, then ops.py done")
                    flagged_fu.update(bad)
                    continue
                why = "; ".join([f"job {i} done {str(js[i].get('ended', ''))[11:16]}" for i, _ in jst]
                                + [f"sub-agent {a[:8]} handed back" for a, _ in ast])
            if why:
                res["closed"].append(f"{t.id}: {why}")
                if apply:
                    old = t.next if t.next and "report pending" not in t.next else ""
                    ops.set_status(t, "done", "; ".join(x for x in [old, "auto-closed: " + why] if x)[:300])
                    ops.event(t.id, "done", "reconcile: " + why); changed = True
                continue
            if jst or ast:
                continue                                   # linked and still live
            if soft:                                       # description match only: never closed automatically
                fin = [a for a in soft if a in ags and ags[a]["finished"]]
                if fin and len(fin) == len(soft):
                    res["flags"].append(f"HANDBACK {t.id}: sub-agent {fin[0][:8]} ({ags[fin[0]]['desc'][:40]}) handed back: "
                                        f"ops.py done {t.id} \"result\" (or task set {t.id} ref= if the match is wrong)")
                continue
            done_inf = [i for i in inf if js[i].get("status") == "done"]
            bad = [i for i in done_inf if fu(js, i)]
            if bad:
                res["flags"].insert(0, f"FAILED-UNITS {t.id}: " + fu_text(js, bad) + " (named job)")
                flagged_fu.update(bad)
                continue
            if inf and len(done_inf) == len(inf):
                res["flags"].append(f"ENDED {t.id}: named job(s) done ({', '.join(done_inf[:3])}): close or update the row")
                continue
            if inf:
                continue
            lim = stale_h / 2 if (t.owner or "") in ("subagent", "claude-task", "codex", C.CODEX_LABEL) else stale_h
            h = hours(t.updated, now)
            if h > lim:
                res["flags"].append(f"STALE {t.id} [{t.owner}]: no job or sub-agent link, unchanged {h:.0f} h")
        if apply and changed:
            ops.save("tasks", tasks)
        ws = [w for w in ops.load("waiting") if w.status == "open"]
        res["ask"] = sum(1 for w in ws if hours(w.since, now) > 48)
    for name, path, lim in (("progress-watch", os.path.join(C.STATE_DIR, "watches", "health.json"), 300),
                            ("job runner", os.path.join(JOBS, "runner.health.json"), 180)):
        try:                                               # watcher presence: who watches the watchers
            h = json.load(open(path))
            age = (now - ts(h.get("time"))).total_seconds()
            if age > lim:
                res["flags"].insert(0, f"WATCHER {name} heartbeat is {age / 60:.0f} min old (limit {lim // 60}): restart it")
        except Exception:
            if os.path.isdir(os.path.dirname(path)) and name == "progress-watch" and "progress-watch" in js:
                res["flags"].insert(0, f"WATCHER {name}: no readable heartbeat file ({path})")
    for i, j in sorted(js.items()):                       # done jobs of mine with failed units whose row is closed / absent
        if j.get("status") == "done" and j.get("owner") == ops.ME and not SERVICE.match(i) and i not in flagged_fu \
                and ts(j.get("ended")) and hours(j.get("ended"), now) < 24 and fu(js, i):
            res["flags"].insert(0, "FAILED-UNITS " + fu_text(js, [i]) + " (row closed or none: reopen / add-task)")
    for i, j in sorted(js.items()):
        if j.get("status") == "running" and j.get("owner") == ops.ME and not SERVICE.match(i) and i not in named \
                and hours(j.get("started"), now) < 48:
            res["norow"].append(i)
    if apply and changed:
        ops.auto_board()
    try:
        tmp = os.path.join(ops.sdir(), "reconcile.json.tmp")
        json.dump(res, open(tmp, "w"), ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(ops.sdir(), "reconcile.json"))
    except OSError:
        pass
    return res


def brief(res, applied):
    out = []
    if res["closed"]:
        out.append(f"RECONCILE {'closed' if applied else 'would close'} {len(res['closed'])}: " + "; ".join(res["closed"])[:260])
    if res["linked"]:
        out.append(f"RECONCILE linked {len(res['linked'])}: " + "; ".join(res["linked"])[:200])
    fl = res["flags"]
    if fl:
        out.append(f"RECONCILE {len(fl)} row(s) need a look: " + " | ".join(fl[:3])[:330] + (f" | +{len(fl) - 3} more" if len(fl) > 3 else ""))
    if res["norow"]:
        out.append("RECONCILE running jobs without a board row: " + ", ".join(res["norow"][:6])
                   + (f" +{len(res['norow']) - 6}" if len(res["norow"]) > 6 else "") + "  (ops.py add-task ... --ref job:ID)")
    if res["ask"]:
        out.append(f"RECONCILE {res['ask']} waiting item(s) older than 48 h: re-ask once with options + a default, or decide")
    return out


def agents_report(n_done=6, now=None):
    """live sub-agents, headless tasks and recent hand-backs as short lines (used by handoff.py)."""
    now_t = time.time()
    ags, js = agents(48), jobs()
    live = sorted([(a["last"], i, a) for i, a in ags.items() if not a["finished"]], reverse=True)
    done = sorted([(a["last"], i, a) for i, a in ags.items() if a["finished"] and a["depth"] == 1], reverse=True)[:n_done]
    age = lambda t: f"{(now_t - t) / 60:.0f} min" if now_t - t < 5400 else f"{(now_t - t) / 3600:.0f} h"
    L = []
    short = lambda p: "*/" + "/".join(p.split(os.sep)[-3:])       # under ~/.claude/projects
    for last, i, a in live:
        if now_t - last > 6 * 3600:
            continue                                               # long silent: gone with an earlier session
        state = "active" if now_t - last < 1800 else "SILENT " + age(last) + " (died with a restart? re-launch)"
        L.append(("live", f"{i[:8]} {a['desc'][:60]} | {state} | prompt = line 1 of {short(a['path'])}"))
    for i, st, tid, prompt in headless(js):
        L.append(("task", f"{i} [{st}] | prompt {prompt.replace(os.path.expanduser('~'), '~')} | out claude_tasks/{tid}/"))
    for last, i, a in done:
        L.append(("done", f"{i[:8]} {a['desc'][:60]} | handed back {age(last)} ago"))
    return L


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", default="run", choices=("run", "agents"))
    ap.add_argument("--apply", action="store_true"); ap.add_argument("--brief", action="store_true")
    ap.add_argument("--json", action="store_true"); ap.add_argument("--stale-h", type=float, default=12.0)
    a = ap.parse_args()
    if a.cmd == "agents":
        for kind, line in agents_report():
            print(f"{kind}\t{line}")
        return 0
    res = run(a.apply, a.stale_h)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1)); return 0
    lines = brief(res, a.apply)
    if a.brief:
        print("\n".join(lines[:6])) if lines else None
        return 0
    print("\n".join(lines) if lines else "RECONCILE in step: every running row has a live job or sub-agent")
    for f in res["flags"][3:]:
        print("  " + f)
    return 0


if __name__ == "__main__":
    sys.exit(main())
