#!/usr/bin/env python3
"""state_line.py - tick.py reduced to ONE line (<= 300 chars) for the wake text, plus the /clear line when the context is
over the threshold. No tokens; read-only apart from what `tick.py --no-mark --no-doc` already does. Never fails loudly."""
import os, re, subprocess, sys
D = os.environ.get("CLEAR_SYNC") or os.path.dirname(os.path.abspath(__file__))


def compress(page):
    g = lambda pat, d="?": (re.search(pat, page, re.M) or [None, d])[1]
    parts = [f"jobs {g(r'^JOBS RUNNING (\d+)', '0')} running, {g(r'^\s*QUEUED/HELD heads (\d+)', '0')} queued, "
             f"{g(r'^\s*FAILED 24h: (\d+)', '0')} failed 24h",
             f"memory {g(r'MemAvailable (\d+) GB')} GB",
             f"usage 5h {g(r'^USAGE 5h ([\d.]+%)')}, week {g(r'week ([\d.]+%)')}",
             f"inbox unread {g(r'^INBOX unread (\d+)', '0')}"]
    rows = re.search(r"^RECONCILE (\d+) row\(s\) need a look", page, re.M)
    norow = re.search(r"^RECONCILE running jobs without a board row: (.*?)(?:\s+\(|$)", page, re.M)
    if rows or norow:
        parts.append("board: " + ", ".join(x for x in [rows and f"{rows.group(1)} row(s) need a look",
                                                        norow and f"{len(norow.group(1).split(','))} job(s) without a row"] if x))
    m = re.search(r"^BOARD .*?READY (\d+)", page, re.M)
    if m and "IDLE CAPACITY: coordinator" in page:
        parts.append(f"IDLE with {m.group(1)} READY items: dispatch the next one")
    return " | ".join(parts)[:300]


def main():
    try:
        page = subprocess.run([sys.executable, os.path.join(D, "tick.py"), "--no-mark", "--no-doc"],
                              capture_output=True, text=True, timeout=60).stdout
        line = compress(page) if page.strip() else "tick.py gave no output"
    except Exception as e:
        line = f"state unavailable ({type(e).__name__}); run tick.py"
    print(line)
    try:   # urgency_enforcement_20261203: capacity line in every wake/heartbeat text (fail-open; revert = .bak_20261203_urgency)
        c = subprocess.run([sys.executable, os.path.join(D, "capacity.py"), "line", "--max", "450"],
                           capture_output=True, text=True, timeout=10).stdout.strip()
        if c:
            print(c + (" (this counts as 'needs action')" if "DISPATCH" in c else ""))
    except Exception:
        pass
    try:
        cp = os.path.join(D, "clear_path.py")
        if os.path.exists(cp):
            w = subprocess.run([sys.executable, cp, "watch"], capture_output=True, text=True, timeout=20).stdout.strip()
            if w:
                print(w)
    except Exception:
        pass


if __name__ == "__main__":
    main()
