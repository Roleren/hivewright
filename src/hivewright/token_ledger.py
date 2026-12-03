#!/usr/bin/env python3
"""token_ledger.py - token use per Claude Code session/day from transcripts (read-only).

Source: ~/.claude/projects/*/*.jsonl and <session>/subagents/*.jsonl. One API response is written as several
'assistant' lines with the same message.id and usage; we count each id once (last line wins).
Weighted tokens (relative to 1 fresh input token):
    W = 1.0*input + 1.25*cache_creation + 0.1*cache_read + 5.0*output
Context size of a turn = input + cache_creation + cache_read.
Trigger of a turn = the last non-tool_result user message before it (turns after tool results inherit it):
    user (typed prompt), task-notif, stop-hook (inbox wake / Stop hook feedback), tick (autonomous loop tick/check,
    /loop wakeups, daily routines), goal (goal check-in), peer (another session's message), other-meta;
    sub-agent transcripts are trigger 'subagent'.
Cache: state/token_ledger_cache.json keyed by file (size, offset); files are parsed incrementally.

Usage: token_ledger.py [--since 24h|7d|2026-11-29] [--session ID-prefix] [--brief] [--days] [--top N] [--projects DIR]
"""
import argparse, json, os, re, sys, glob, statistics as st
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone, timedelta
from collections import defaultdict

W = dict(input=1.0, cache_creation=1.25, cache_read=0.1, output=5.0)
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(C.STATE_DIR, "token_ledger_cache.json")
ROOT = os.path.expanduser("~/.claude/projects")


def classify(d):
    m = d.get("message", {})
    c = m.get("content")
    if isinstance(c, list):
        if any(x.get("type") == "tool_result" for x in c if isinstance(x, dict)):
            return None
        c = "".join(x.get("text", "") for x in c if isinstance(x, dict))
    c = (c or "")[:200].lstrip()
    if c.startswith("<task-notification"): return "task-notif"
    if c.startswith("Stop hook feedback"): return "stop-hook"
    if c.startswith(("# Autonomous loop", "[1 prior /loop", "[2 prior /loop", "DAILY ", "[3 prior /loop")) or "prior /loop wakeup" in c[:40]:
        return "tick"
    if c.startswith("Goal check-in"): return "goal"
    if c.startswith("Another Claude session"): return "peer"
    if d.get("isMeta"): return "other-meta"
    return "user"


def parse_file(path, ent, sub):
    size = os.path.getsize(path)
    if ent and ent["size"] == size:
        return ent
    if not ent or size < ent["offset"]:
        ent = dict(size=0, offset=0, trig="user", recs={})
    with open(path, "rb") as f:
        f.seek(ent["offset"])
        data = f.read()
    end = data.rfind(b"\n") + 1
    for line in data[:end].split(b"\n"):
        if not line or line.startswith(b'{"type":"api-request') or line.startswith(b'{"type":"attachment'):
            continue
        is_a = b'"type":"assistant"' in line
        is_u = b'"type":"user"' in line
        if not (is_a or is_u):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        if d.get("type") == "user":
            t = classify(d)
            if t: ent["trig"] = t
        elif d.get("type") == "assistant":
            m = d.get("message", {})
            u = m.get("usage")
            if not u or m.get("model") == "<synthetic>": continue
            mid = m.get("id") or d.get("uuid")
            ent["recs"][mid] = [d.get("timestamp", ""), u.get("input_tokens", 0) or 0,
                                u.get("cache_creation_input_tokens", 0) or 0,
                                u.get("cache_read_input_tokens", 0) or 0, u.get("output_tokens", 0) or 0,
                                "subagent" if sub else ent["trig"]]
    ent["offset"] += end
    ent["size"] = size
    return ent


def wt(r): return r[1] * W["input"] + r[2] * W["cache_creation"] + r[3] * W["cache_read"] + r[4] * W["output"]


def parse_since(s):
    m = re.fullmatch(r"(\d+)([hdm])", s)
    now = datetime.now(timezone.utc)
    if m:
        n = int(m[1]); return now - timedelta(**{dict(h="hours", d="days", m="minutes")[m[2]]: n})
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


def load(since, root, session=None):
    try: cache = json.load(open(CACHE))
    except Exception: cache = {}
    files = {}
    for p in glob.glob(os.path.join(root, "*", "*.jsonl")) + glob.glob(os.path.join(root, "*", "*", "subagents", "*.jsonl")):
        files[p] = os.stat(p)
    out, dirty = [], False
    for p, s in files.items():
        sub = "/subagents/" in p
        sid = p.split("/")[-3] if sub else os.path.basename(p)[:-6]
        if session and not sid.startswith(session): continue
        ent = cache.get(p)
        stale = not ent or ent["size"] != s.st_size
        if stale and datetime.fromtimestamp(s.st_mtime, timezone.utc) < since and not ent:
            continue  # never parsed and untouched since the window: skip
        if stale:
            ent = parse_file(p, ent, sub); cache[p] = ent; dirty = True
        proj = p.split("/")[-4 if sub else -2].replace(C.project_key(C.WORKSPACE) + "-", "")[:40]
        for r in ent["recs"].values():
            out.append((sid, proj, r))
    if dirty:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        tmp = CACHE + ".tmp%d" % os.getpid()
        json.dump(cache, open(tmp, "w")); os.replace(tmp, CACHE)
    cut = since.strftime("%Y-%m-%dT%H:%M:%S")
    return [x for x in out if x[2][0] >= cut]


def k(x): return f"{x/1e6:.1f}M" if x >= 1e6 else f"{x/1e3:.0f}k"


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--since", default="24h"); a.add_argument("--session"); a.add_argument("--brief", action="store_true")
    a.add_argument("--days", action="store_true"); a.add_argument("--top", type=int, default=5)
    a.add_argument("--projects", default=ROOT)
    a = a.parse_args()
    rows = load(parse_since(a.since), a.projects, a.session)
    if not rows: print("no turns"); return
    rows.sort(key=lambda x: x[2][0])
    tot = sum(wt(r[2]) for r in rows)
    by_s = defaultdict(list)
    for sid, proj, r in rows: by_s[(sid, proj)].append(r)
    by_t = defaultdict(lambda: [0, 0.0])
    for _, _, r in rows:
        by_t[r[5]][0] += 1; by_t[r[5]][1] += wt(r)
    ctxs = [r[2][1] + r[2][2] + r[2][3] for r in rows]
    top = sorted(by_s.items(), key=lambda kv: -sum(wt(r) for r in kv[1]))
    if a.brief:
        main_ = [r[2] for r in rows if r[2][5] != "subagent"] or [r[2] for r in rows]
        mc = [r[1] + r[2] + r[3] for r in main_]
        wk = sum(v[1] for t, v in by_t.items() if t in ("task-notif", "stop-hook", "peer"))
        print(f"tokens {a.since}: {len(rows)} turns, weighted {k(tot)}, ctx median {k(st.median(mc))} max {k(max(mc))} (last {k(mc[-1])})")
        print("top: " + "; ".join(f"{s[:8]} {len(v)}t {k(sum(wt(r) for r in v))}" for (s, _), v in top[:3]))
        print("by trigger: " + ", ".join(f"{t} {v[0]}t/{100*v[1]/tot:.0f}%" for t, v in sorted(by_t.items(), key=lambda kv: -kv[1][1])))
        print(f"wake share (notif+hook+peer) {100*wk/tot:.0f}% of weighted")
        return
    print(f"since {a.since}: {len(rows)} turns, weighted {k(tot)} (W=in+1.25cw+0.1cr+5out), ctx median {k(st.median(ctxs))} max {k(max(ctxs))}")
    print("\nby trigger (turns, weighted, share):")
    for t, v in sorted(by_t.items(), key=lambda kv: -kv[1][1]): print(f"  {t:11s} {v[0]:6d} {k(v[1]):>8s} {100*v[1]/tot:5.1f}%")
    print("\ntop sessions (id, project, turns, weighted, ctx median/max, out tokens):")
    for (sid, proj), v in top[:a.top]:
        c = [r[1] + r[2] + r[3] for r in v]
        print(f"  {sid[:8]} {proj[:34]:34s} {len(v):5d} {k(sum(wt(r) for r in v)):>8s} {k(st.median(c)):>6s}/{k(max(c)):>6s} {k(sum(r[4] for r in v))}")
    if a.days or True:
        day = defaultdict(lambda: [0, 0.0])
        for _, _, r in rows: day[r[0][:10]][0] += 1; day[r[0][:10]][1] += wt(r)
        print("\nper day:"); [print(f"  {d} {v[0]:5d} turns {k(v[1]):>8s}") for d, v in sorted(day.items())]


if __name__ == "__main__":
    main()
