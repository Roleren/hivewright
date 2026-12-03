#!/usr/bin/env python3
"""hivewright plugins: list the enabled plugins and what each adds (commands, runners, recall rules, config defaults)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

ms = C.plugins()
if not ms:
    print("no plugins enabled (set [plugins] enabled = [...] in the config or HIVEWRIGHT_PLUGINS=name,...)")
for m in ms:
    print("%s: %s  (%s)" % (m["name"], m.get("description", ""), m["_dir"]))
    for k, v in m.get("commands", {}).items():
        print("  command  %-14s %s" % (k, v.get("help", "")))
    for k in m.get("runners", {}):
        print("  runner   %s" % k)
    for r in m.get("recall_rules", []):
        print("  rule     %s" % r.get("name", r["trigger"][:30]))
    if m.get("config_defaults"):
        print("  config   " + ", ".join(m["config_defaults"]))
