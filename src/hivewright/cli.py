"""hivewright <command> [args...]: one front door for every tool. Each command runs the tool file in a fresh
interpreter (os.execv), exactly as hooks and job runners call it by path, so behaviour is identical either way."""
import os, sys

PKG = os.path.dirname(os.path.abspath(__file__))

# command -> (file relative to the package, one-line help)
COMMANDS = {
    # coordination core
    "sync":        ("agent_sync.py", "messages + acks, leased locks, install gate, job runner, external mailbox"),
    "board":       ("ops.py", "task board (single source of truth; renders TODO/<coordinator>.md)"),
    "reconcile":   ("reconcile.py", "reconcile the board with jobs, sub-agents and task folders"),
    "tick":        ("tick.py", "one compact status page for the coordinator (inbox, board, jobs, guards)"),
    "handoff":     ("handoff.py", "write HANDOFF.md: the brief a fresh/compacted session starts from"),
    "brief":       ("brief.py", "write a sub-agent brief with a fixed report contract; check RESULT.txt"),
    "jobstat":     ("jobstat.py", "per-job progress lines (which scripts running jobs use)"),
    # memory / recall
    "hm":          ("hm.py", "search the hivemind catalog of earlier work (scripts, reports, figures, notes)"),
    "hm-build":    ("hm_build.py", "rebuild the master hivemind catalog"),
    "hm-index":    ("hm_index.py", "personal hivemind indices (add/build/list/refresh)"),
    "recall":      ("recall.py", "rules + earlier work + code + versions for some words, in one call"),
    "products":    ("products_build.py", "catalog of stored data products (optional)"),
    # guards / budgets
    "capacity":    ("capacity.py", "idle-worker / urgency guard: brief, line, stop-hook check, snooze"),
    "budget":      ("resource_budget.py", "shared memory/CPU claims across users (run/claim/status/publish)"),
    "api-guard":   ("api_guard.py", "prepaid API spend guard (day cap, credit stop)"),
    "codex-quota": ("codex_quota.py", "Codex quota window check"),
    "clear-path":  ("clear_path.py", "context-size check and /clear preparation (pre/post)"),
    "sweep":       ("postclear_sweep.py", "find and stop orphaned waiters / leftover loops"),
    "waiter-lint": ("waiter_lint.py", "PreToolUse hook: block self-matching or unbounded waits"),
    "memory-lint": ("memory_lint.py", "lint an agent memory folder (size, links, duplicates)"),
    "ledger":      ("token_ledger.py", "token usage ledger from Claude Code transcripts"),
    # watchers
    "presence":    ("presence_supervisor.py", "liveness + unread-mail watchdog with quiet hours"),
    "progress":    ("progress_watch.py", "token-free progress watch for long jobs (heartbeats, stalls)"),
    "triage":      ("wake_triage.py", "inbox watcher for hooks: urgent now, the rest as a digest"),
    "watch":       ("claude_wake_watch.py", "simple inbox watcher (fallback for triage)"),
    "recall-hook": ("recall_hook.py", "UserPromptSubmit / PreToolUse(Agent) hook: inject recall hits"),
    "source-cache": ("source_cache.py", "shared cache for public records fetched over HTTP (one copy, rate-limited)"),
    "config":      ("hw_config.py", "print a resolved config value (state_dir, instance, mailbox, ...)"),
}
HOOKS = sorted(f[:-3] for f in os.listdir(os.path.join(PKG, "hooks")) if f.endswith(".sh"))
RUNNERS = sorted(f[:-3] for f in os.listdir(os.path.join(PKG, "runners")) if f.endswith(".sh"))


def usage():
    w = max(map(len, COMMANDS))
    lines = ["usage: hivewright <command> [args...]", ""]
    lines += ["  %-*s  %s" % (w, k, v[1]) for k, v in COMMANDS.items()]
    lines += ["  %-*s  %s" % (w, "discord", "Discord bridge plugin (setup/run/say/status/verify)"),
              "  %-*s  %s" % (w, "hook NAME", "run a Claude Code hook script: " + ", ".join(HOOKS)),
              "  %-*s  %s" % (w, "run NAME", "run a headless task runner: " + ", ".join(RUNNERS)),
              "  %-*s  %s" % (w, "path NAME", "print the absolute path of a tool/hook (for settings.json)"), ""]
    return "\n".join(lines)


def resolve(cmd, rest):
    if cmd in COMMANDS:
        return [sys.executable, os.path.join(PKG, COMMANDS[cmd][0])] + rest
    if cmd in ("hook", "run") and rest:
        d = "hooks" if cmd == "hook" else "runners"
        f = os.path.join(PKG, d, rest[0] + ".sh")
        if os.path.exists(f):
            return ["bash", f] + rest[1:]
    if cmd == "discord":
        os.chdir(os.path.join(PKG, "plugins", "discord"))
        return [sys.executable, "-m", "agent_discord"] + rest
    return None


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(usage()); return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "path" and rest:
        n = rest[0]
        for c in ([os.path.join(PKG, COMMANDS[n][0])] if n in COMMANDS else []) + \
                 [os.path.join(PKG, "hooks", n + ".sh"), os.path.join(PKG, "runners", n + ".sh"), os.path.join(PKG, n)]:
            if os.path.exists(c):
                print(c); return 0
        sys.exit("unknown tool: %s" % n)
    if cmd == "--version":
        from hivewright import __version__
        print(__version__); return 0
    av = resolve(cmd, rest)
    if av is None:
        sys.stderr.write(usage() + "\nunknown command: %s\n" % cmd); return 2
    os.execvp(av[0], av)


def hm_main():
    sys.exit(main(["hm"] + sys.argv[1:]))


def sync_main():
    sys.exit(main(["sync"] + sys.argv[1:]))


def entry():
    sys.exit(main())
