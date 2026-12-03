#!/usr/bin/env python3
"""clear_path.py - deterministic /clear path for coordinator (wake plan 2026-12-01, Owner 22:22 UTC). No LLM, < 2 s.

  pre  [--note "text"]   before /clear: reconcile the board (--apply), write HANDOFF.md, list what survives and what is
                         not registered, save state/clear_ready.json, print "READY FOR /clear" (<= 15 lines)
  post                   SessionStart check (clear|compact|resume|startup): what is STILL RUNNING (do not relaunch), what
                         HANDED BACK recently (do not redo), the owner's last messages verbatim, open flags, the pre note
  dup  "<description>"   duplicate guard for a new sub-agent / lead: similar live or just-finished work (exit 0 always)
  ctx                    context size of the main session now (tokens) and the /clear threshold
  watch                  one line when the context is over the threshold (CLEAR_AT, default 275000), else nothing

Facts this encodes (measured 1 Dec 2026, REVIEW_CLEAR.md): in-session background sub-agents and background commands
SURVIVE /clear (same process); their hand-backs arrive in the new session. Only a restart of the claude process ends them.
Env for tests: CLEAR_PROJECT (transcript dir), CLEAR_SYNC (agent_sync dir), CLEAR_AT.
"""
import glob, json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

SYNC = os.environ.get("CLEAR_SYNC") or C.INSTANCE
PROJECT = os.environ.get("CLEAR_PROJECT") or os.path.join(C.CLAUDE_PROJECTS, C.PROJECT_KEY)
CLEAR_AT = int(os.environ.get("CLEAR_AT", "275000"))
READY = os.path.join(C.STATE_DIR, "clear_ready.json")
WORD = re.compile(r"[a-z0-9][a-z0-9._]{3,}")
STOP = set("lead agent fable opus sonnet with from that this then into after review check make run the and for task "
           "sub-agent subagent claude restart continue iteration".split())
now = time.time


def cut(s, n):
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def age(t):
    s = now() - t
    return f"{s/60:.0f} min" if s < 5400 else f"{s/3600:.1f} h"


def transcripts():
    return sorted(glob.glob(os.path.join(PROJECT, "*.jsonl")), key=os.path.getmtime, reverse=True)


def ctx_tokens():
    """context size at the last main-thread model call (input + cache read + cache write)"""
    for f in transcripts()[:1]:
        with open(f, "rb") as fh:
            fh.seek(0, 2); size = fh.tell(); fh.seek(max(0, size - 600_000))
            tail = fh.read().decode("utf8", "replace").splitlines()
        for l in reversed(tail):
            if '"usage"' not in l or '"assistant"' not in l:
                continue
            try:
                d = json.loads(l)
            except ValueError:
                continue
            if d.get("type") != "assistant" or d.get("isSidechain"):
                continue
            u = (d.get("message") or {}).get("usage") or {}
            n = u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            if n:
                return n
    return 0


def owner_last(n=5, max_files=2):
    """the owner's last typed terminal prompts, verbatim (origin.kind == human), newest last"""
    out = []
    for f in transcripts()[:max_files]:
        got = []
        with open(f, encoding="utf8", errors="replace") as fh:
            for l in fh:
                if '"human"' not in l or '"type":"user"' not in l.replace('": "', '":"'):
                    continue
                try:
                    d = json.loads(l)
                except ValueError:
                    continue
                if d.get("type") != "user" or (d.get("origin") or {}).get("kind") != "human":
                    continue
                c = (d.get("message") or {}).get("content")
                txt = c if isinstance(c, str) else " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
                if txt.strip():
                    got.append((d.get("timestamp", "")[:16].replace("T", " "), txt.strip()))
        out = got[-n:] + out
        if len(out) >= n:
            break
    return out[-n:]


def rec():
    sys.path.insert(0, SYNC)
    import reconcile                       # read-only helpers (agents, jobs, headless)
    return reconcile


def agents_view(done_h=3.0):
    """-> (live, done, tasks): live = unfinished and active in the last 6 h; done = handed back in the last done_h h"""
    R = rec()
    ags, js = R.agents(48), R.jobs()
    t = now()
    live = [dict(id=i, desc=a["desc"], last=a["last"], path=a["path"], depth=a["depth"]) for i, a in ags.items()
            if not a["finished"] and t - a["last"] < 6 * 3600]
    done = [dict(id=i, desc=a["desc"], last=a["last"], path=a["path"]) for i, a in ags.items()
            if a["finished"] and a["depth"] == 1 and t - a["last"] < done_h * 3600]
    tasks = [dict(id=i, status=st, prompt=p, out=f"claude_tasks/{tid}/") for i, st, tid, p in R.headless(js)]
    live.sort(key=lambda a: -a["last"]); done.sort(key=lambda a: -a["last"])
    return live, done, tasks


def sh(args, timeout=20):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "") + (r.stderr[-300:] if r.returncode else "")
    except Exception as e:
        return f"({os.path.basename(args[-1])} failed: {type(e).__name__})"


def inbox_counts():
    new = glob.glob(os.path.join(C.STATE_DIR, "inbox", C.COORDINATOR, "new", "*.json"))
    try:
        held = len((json.load(open(os.path.join(C.STATE_DIR, "wake_triage_pending_%s.json" % C.COORDINATOR))).get("pending") or {}))
    except Exception:
        held = 0
    return len(new), held


def pre(note=""):
    t0 = now()
    flags = [l for l in sh([sys.executable, os.path.join(SYNC, "reconcile.py"), "--apply", "--brief"]).splitlines() if l.strip()]
    ho = sh([sys.executable, os.path.join(SYNC, "handoff.py")]).strip().splitlines()
    live, done, tasks = agents_view()
    unread, held = inbox_counts()
    c = ctx_tokens(); hk = owner_last()
    state = dict(utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), ctx=c, note=note, live=live, done=done, tasks=tasks,
                 flags=flags, unread=unread, held=held, owner_last=hk)
    os.makedirs(os.path.dirname(READY), exist_ok=True)
    tmp = READY + f".{os.getpid()}.tmp"
    json.dump(state, open(tmp, "w"), ensure_ascii=False, indent=1); os.replace(tmp, READY)
    out = [f"READY FOR /clear ({time.strftime('%H:%M', time.gmtime())} UTC, context {c//1000}k, checked in {now()-t0:.1f} s). "
           "Nothing has to finish first: tell Owner he can type /clear now."]
    out.append(f"SURVIVE /clear, report to the new session: {len(live)} sub-agent(s), background commands; "
               f"{len(tasks)} headless task(s) and all runner jobs are independent of the session.")
    for a in live[:6]:
        out.append(f"  running {a['id'][:8]} {cut(a['desc'], 60)} (active {age(a['last'])} ago)")
    if unread or held:
        out.append(f"INBOX: {unread} unread ({held} held for the digest): stay unread, delivered again after the clear.")
    out += [cut(f, 240) for f in flags[:3]]
    if note:
        out.append("NOTE saved for the new session: " + cut(note, 200))
    out.append("NOT REGISTERED BY CODE: anything you only planned in this conversation. If there is such a thing, run "
               "`clear_path.py pre --note \"...\"` once; otherwise say ready. " + (ho[-1] if ho else ""))
    return "\n".join(out[:15])


def post(maxch=3400):
    live, done, tasks = agents_view()
    try:
        st = json.load(open(READY))
    except Exception:
        st = {}
    out = ["POST-CLEAR CHECK (code): /clear does not stop sub-agents, background commands, headless tasks or runner jobs."]
    if live:
        out.append(f"STILL RUNNING in this process, will hand back HERE: do NOT relaunch ({len(live)}):")
        out += [f"  {a['id'][:8]} {cut(a['desc'], 70)} | active {age(a['last'])} ago" for a in live[:8]]
    if tasks:
        out.append("HEADLESS: " + "; ".join(f"{t['id']} [{t['status']}]" for t in tasks[:6]))
    hk = owner_last()
    if hk:
        out.append("OWNER'S LAST MESSAGES (verbatim, UTC; check each is done or on the board before new work):")
        out += [f"  {t[5:]} | {cut(x, 260)}" for t, x in hk]
    if done:
        out.append(f"HANDED BACK in the last 3 h: DONE, read the report before redoing ({len(done)}):")
        out += [f"  {a['id'][:8]} {cut(a['desc'], 70)} | {age(a['last'])} ago" for a in done[:6]]
    flags = [l for l in sh([sys.executable, os.path.join(SYNC, "reconcile.py"), "--brief"]).splitlines() if l.strip()]
    out += [cut(f, 260) for f in flags[:3]]
    if st.get("note") and now() - time.mktime(time.strptime(st["utc"], "%Y-%m-%dT%H:%M:%SZ")) + time.timezone < 6 * 3600:
        out.append("NOTE from before the clear: " + cut(st["note"], 300))
    out.append("Before starting any lead: clear_path.py dup \"<description>\".")
    txt = "\n".join(out)
    return txt if len(txt) <= maxch else txt[: maxch - 20] + "\n… (cut: HANDOFF.md)"


def words(s):
    return set(w for w in WORD.findall(s.lower()) if w not in STOP)


def dup(desc):
    live, done, tasks = agents_view(done_h=6.0)
    w = words(desc); hits = []
    for kind, items in (("RUNNING sub-agent", live), ("HANDED BACK", done), ("HEADLESS task", tasks)):
        for a in items:
            other = words(a.get("desc") or a.get("id", "").replace("-", " ") + " " + os.path.basename(a.get("prompt", "")))
            sh_ = w & other
            if len(sh_) >= 2 or (sh_ and len(sh_) >= 0.5 * min(len(w), len(other))):
                when = f", {age(a['last'])} ago" if a.get("last") else f" [{a.get('status')}]"
                hits.append(f"POSSIBLE DUPLICATE: {kind} {a['id'][:28]} \"{cut(a.get('desc') or a.get('prompt', ''), 70)}\"{when} "
                            f"(shared: {', '.join(sorted(sh_)[:4])})")
    return "\n".join(hits[:4])


def watch():
    c = ctx_tokens()
    if c < CLEAR_AT:
        return ""
    return (f"CONTEXT {c//1000}k > {CLEAR_AT//1000}k: state is saved by code and sub-agents survive, so at the next quiet moment "
            "tell Owner: \"ready for /clear\" (one line; no preparation needed).")


def main():
    a = sys.argv[1:] or ["ctx"]
    if a[0] == "pre":
        print(pre(a[a.index("--note") + 1] if "--note" in a and len(a) > a.index("--note") + 1 else ""))
    elif a[0] == "post":
        print(post())
    elif a[0] == "dup":
        o = dup(" ".join(a[1:]))
        if o:
            print(o)
    elif a[0] == "watch":
        o = watch()
        if o:
            print(o)
    else:
        c = ctx_tokens(); print(f"context {c} tokens ({c//1000}k); /clear threshold {CLEAR_AT//1000}k; {'OVER' if c >= CLEAR_AT else 'under'}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:                      # a hook helper must never break the session
        print(f"clear_path.py error: {type(e).__name__}: {e}", file=sys.stderr); sys.exit(0)
