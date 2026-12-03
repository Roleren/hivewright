#!/usr/bin/env python3
"""ml-runs (sketch): one line per run folder <runs_dir>/<run>/run.json (+ metrics.jsonl, DONE marker).
Shows the shape of a plugin script: read paths from hw_config, print plain text, no model calls."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "src", "hivewright"))
import hw_config as C  # noqa: E402

root = C.path("ml_lab", "runs_dir", "~/runs")
for run in sorted(os.listdir(root)) if os.path.isdir(root) else []:
    d = os.path.join(root, run)
    try:
        meta = json.load(open(os.path.join(d, "run.json")))
    except (OSError, ValueError):
        continue
    last = ""
    try:
        last = open(os.path.join(d, "metrics.jsonl")).read().strip().splitlines()[-1][:80]
    except (OSError, IndexError):
        pass
    state = "done" if os.path.exists(os.path.join(d, "DONE")) else "running"
    print("%-24s %-8s eval_set=%s  %s" % (run, state, meta.get("eval_set", "?"), last))
