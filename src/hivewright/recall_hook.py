#!/usr/bin/env python3
"""Automatic recall for coordinator, v2 "diet" (token plan 2026-11-30, point 5; v1 = recall_hook.py, kept).

Same triggers as v1 (Owner 2026-11-27: recall must run automatically):
  UserPromptSubmit  -> the user's prompt                   (JSON additionalContext on stdout)
  PreToolUse Agent  -> the sub-agent description + prompt  (JSON additionalContext on stdout)
  wake <text>       -> inbox text (called by hook_waiter2.sh; plain text on stdout; session id from HOOK_SESSION_ID)
Diet vs v1:
  - injected recall capped at MEM = C.MEMORY_DIR.replace(os.path.expanduser("~"), "~", 1).rstrip("/") + "/"
MAXCH = 1200 characters (v1 3000), each hit line cut to ~150 characters;
  - per-session seen-set state/recall_seen/<session>.json: a hit already injected in this session is not injected again
    (session_context2.sh deletes the set on SessionStart, i.e. after clear/compact/resume when the context is rebuilt);
  - the CHECK BEFORE ACTING paragraph once per session, afterwards nothing (the rule is in memory/AGENTS.md anyway);
  - hits from files that are already in the context are dropped (MEMORY.md, the AGENTS.md chain, ROSTER.md);
  - CODE only for explicit speed/C++ words (v1 also fired on 'code', 'function', 'implemented'...), placeholder lines
    '(no ...)' and the hm footer dropped; VERSIONS kept (they only appear for package names) but de-duplicated.
Never blocks: any failure prints nothing and exits 0.
"""
import hashlib, json, os, re, subprocess, sys, time
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

RECALL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recall.py")
D = os.path.dirname(os.path.abspath(__file__))
SEEN_DIR = os.path.join(C.STATE_DIR, "recall_seen")
CHECK = ("CHECK BEFORE ACTING (automatic): is this an instance of a rule or earlier decision? done/analysed before? "
         "already implemented (function, script, stored product)? which version is loaded? is there a fast/C++ version? "
         "Read the recall lines below; if they are not enough, run recall/hm with better words before answering.")
NOISE = re.compile(r"\[[0-9TZ-]+\]|\d{4}-\d\d-\d\dT[\d:+.]+|signed:\S+|->|\(external\)|\(alert\)|\(info\)|"
                   r"\[SIGNED [^\]]*\]|" + re.escape(C.COORDINATOR) + "|" + re.escape(C.REMOTE_WORKER) + r"|presence-supervisor|refs:.*|/home/\S+|\S+\.json")
IN_CONTEXT = re.compile(r"/memory/MEMORY\.md:|/AGENTS\.md:|/prompts/ROSTER\.md:")
STRONG_CODE = {"c++", "cpp", "rcpp", "fast", "faster", "speed", "slow", "runtime", "optimise", "optimize", "rewrite"}
MEM = C.MEMORY_DIR.replace(os.path.expanduser("~"), "~", 1).rstrip("/") + "/"
SW = C.WORKSPACE.replace(os.path.expanduser("~"), "~", 1).rstrip("/") + "/"
MAXCH = 1200
LINECH = 150
# 2026-12-02 (Owner w68, postclear_and_api_20261202): the waiter rule goes into every sub-agent prompt that may wait;
# waiter_lint.py (PreToolUse Bash) blocks violations, this line makes the sub-agent write it right the first time.
WAITER_TRIG = re.compile(r"\b(wait|waiter|until|background|pgrep|poll|monitor|watch|sleep|job|runner|loop)", re.I)
WAITER_RULE = ("RULE waiter (put this line in the sub-agent prompt): Waiting: never 'until ! pgrep -f X' (it matches your own "
               "shell). Wait on a done-marker file your job writes, on a real pid (kill -0 PID), or on 'agent_sync.py job show "
               "<id>' state, always with a time limit (timeout N bash -c '...' or a deadline), and say what happens on expiry. "
               "Leave no background loop running when you hand back. (waiter_lint.py blocks violations.)")
# 2026-12-02 (ops_fixes_20261202): source_cache rule ported back from v1 (recall_hook.py TRIGGERS); deterministic over the
# FULL text (recall sees only ~40 words). Injected on every matching prompt / Agent launch / wake, no per-session dedup.
SRC_TRIG = re.compile(r"\b(NCBI|E-?utilities|efetch|esearch|GEO\b|GSE\d|GSM\d|SRA\b|SRP\d|SRR\d|SRX\d|ERR\d|BioProject|PRJ[NEDA]|"
                      r"BioSample|SAM[NED]\d|ENA\b|PubMed|PMID|PMC\b|PMC\d|Europe ?PMC|Cellosaurus|paper|publication|"
                      r"first author|affiliation)", re.I)
SRC_RULE = ("RULE source_cache: fetch GEO/SRA/BioProject/BioSample/ENA/PubMed/PMC/Europe PMC/Cellosaurus ONLY via "
            "hivewright source-cache get <kind> <id> (or `from source_cache import get`); "
            "never direct HTTP or a private cache. Put this line verbatim in every sub-agent prompt that may fetch such records.")


def seen_path(sid):
    sid = re.sub(r"[^A-Za-z0-9_-]", "", sid or "")[:64] or "nosession"
    return os.path.join(SEEN_DIR, sid + ".json")


def load_seen(sid):
    try:
        return json.load(open(seen_path(sid)))
    except Exception:
        return {"check": False, "hits": []}


def save_seen(sid, s):
    try:
        os.makedirs(SEEN_DIR, exist_ok=True)
        s["hits"] = s["hits"][-2000:]
        p = seen_path(sid); tmp = p + ".%d.tmp" % os.getpid()
        json.dump(s, open(tmp, "w")); os.replace(tmp, p)
        # housekeeping: drop seen-sets older than 3 days
        if int(time.time()) % 20 == 0:
            for f in os.listdir(SEEN_DIR):
                fp = os.path.join(SEEN_DIR, f)
                if time.time() - os.path.getmtime(fp) > 3 * 86400:
                    os.remove(fp)
    except Exception:
        pass


def key(line):
    m = re.match(r"\s*(\S+?:\d+):", line)          # rule hits: path:line
    k = m.group(1) if m else re.sub(r"\s+", " ", line.strip())
    return hashlib.sha1(k.encode()).hexdigest()[:16]


def run_recall(text, n, code):
    text = NOISE.sub(" ", text)
    text = " ".join(text.split()[:40])
    if len(text) < 8:
        return ""
    ws = set(re.findall(r"[a-z0-9+_.-]+", text.lower()))
    code = code and bool(STRONG_CODE & ws)
    args = [RECALL, "-n", str(n)] + ([] if code else ["--no-code"]) + [text]
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=25).stdout
    except Exception:
        return ""


def diet(raw, seen):
    """filter recall output: drop in-context files, placeholders, footer, already-seen hits; cap size"""
    out, header, hits, size = [], None, set(seen["hits"]), 0
    for line in raw.splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):                       # section header
            header = line.split("(")[0].strip(); continue
        s = line.strip()
        if s.startswith("(") or s.startswith("# built") or IN_CONTEXT.search(s):
            continue
        if s.startswith("staged libs:"):
            s = "  " + s
        k = key(s)
        if k in hits:
            continue
        s = s.replace(MEM, "~mem/").replace(SW, "~sw/")
        s = s if len(s) <= LINECH else s[: LINECH - 1] + "…"
        add = ([header + ":"] if header else []) + ["  " + s]
        need = sum(len(a) + 1 for a in add)
        if size + need > MAXCH:
            break
        out += add; size += need; header = None
        hits.add(k); seen["hits"].append(k)
    return "\n".join(out)


def build(text, n, code, sid):
    seen = load_seen(sid)
    body = diet(run_recall(text, n, code), seen)
    parts = []
    if not seen.get("check"):
        parts.append(CHECK); seen["check"] = True
    if body:
        parts.append("recall (new hits only; ~sw = " + SW.rstrip("/") + ", ~mem = my memory dir):\n" + body)
    save_seen(sid, seen)
    return "\n".join(parts)


def clear_extra(name, ev):
    """UserPromptSubmit: note that Owner is at the terminal (adaptive digest, progress_watch) + the /clear line when the
    context is over the threshold. PreToolUse Agent: duplicate guard against live / just-finished sub-agents and tasks."""
    cp = os.path.join(D, "clear_path.py")
    try:
        if name == "UserPromptSubmit":
            if not ev.get("prompt", "").lstrip().startswith(("<", "#")) and not os.environ.get("RECALL_HOOK_TEST"):
                with open(os.path.join(C.STATE_DIR, "owner_terminal_last.ts"), "w") as f:
                    f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
            args = ["watch"]
        else:
            args = ["dup", str((ev.get("tool_input") or {}).get("description", ""))]
        if not os.path.exists(cp):
            return ""
        return subprocess.run([sys.executable, cp] + args, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


def capacity_line(sid):
    """urgency_enforcement_20261203: idle-capacity/aging line (capacity.py, level >= 2) at most once per 30 min per
    session. Fail-open; disable with CAPACITY_GUARD=off or state/capacity_guard.off; revert = .bak_20261203_urgency."""
    try:
        seen = load_seen(sid)
        if time.time() - float(seen.get("cap_at", 0)) < 1800:
            return ""
        c = subprocess.run([sys.executable, os.path.join(D, "capacity.py"), "line", "--min", "2", "--max", "450"],
                           capture_output=True, text=True, timeout=8).stdout.strip()
        if c:
            seen["cap_at"] = time.time(); save_seen(sid, seen)
        return c
    except Exception:
        return ""


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "wake":
        txt = " ".join(sys.argv[2:])
        out = build(txt[:600], 3, False, os.environ.get("HOOK_SESSION_ID", ""))
        if SRC_TRIG.search(txt):
            out = "\n".join(x for x in (out, SRC_RULE) if x)
        print(out)
        return
    try:
        ev = json.load(sys.stdin)
    except Exception:
        return
    name, sid = ev.get("hook_event_name", ""), ev.get("session_id", "")
    if name == "UserPromptSubmit":
        text, n, code = ev.get("prompt", ""), 4, True
    elif name == "PreToolUse":
        ti = ev.get("tool_input", {}) or {}
        text, n, code = f"{ti.get('description', '')} {ti.get('prompt', '')[:400]}", 4, True
    else:
        return
    out = build(text, n, code, sid)
    out = "\n".join(x for x in (out, clear_extra(name, ev)) if x)        # wake plan 2026-12-01 (clear_path.py)
    if name == "UserPromptSubmit":
        out = "\n".join(x for x in (out, capacity_line(sid)) if x)       # urgency_enforcement_20261203
    full = ev.get("prompt", "") if name == "UserPromptSubmit" else \
        f"{(ev.get('tool_input') or {}).get('description', '')} {(ev.get('tool_input') or {}).get('prompt', '')}"
    if SRC_TRIG.search(full):
        out = "\n".join(x for x in (out, SRC_RULE) if x)
    if name == "PreToolUse":
        ti = ev.get("tool_input", {}) or {}
        if WAITER_TRIG.search(f"{ti.get('description', '')} {ti.get('prompt', '')}"):
            out = "\n".join(x for x in (out, WAITER_RULE) if x)
    if not out:
        return
    print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": out}}))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
