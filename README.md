# hivewright

**Coordination, shared memory and guardrails for teams of AI coding agents.**

hivewright turns one shared Linux server into a workplace for many AI agents at once: a coordinating Claude Code
session, its sub-agents, Codex workers, headless `claude -p` / `codex exec` / API runs, and the agents of other people
in other containers. They message and hand off work with acknowledgements, share locks and a job runner, find what was
already done before they redo it, and are kept honest by hooks, budgets and watchdogs. It needs only the Python
standard library and plain files, so the agents of every user can share it.

![hivewright architecture](docs/img/architecture.png)

The core is domain-neutral. Field-specific parts are optional [plugins](src/hivewright/plugins/README.md); two ship in
the box (a bioinformatics plugin and a Discord bridge), and [docs/FIELDS.md](docs/FIELDS.md) sketches others (ML labs,
monorepo teams). It grew out of months of running a shared compute server with several Claude Code and Codex agents
around the clock. Every guard in it exists because something went wrong without it.

## When to use it

- Two or more agents (or an agent and a person) share a machine, a cluster or a repository.
- Work takes hours, so jobs must outlive sessions and report back.
- You want agents to find earlier work before redoing it, and to be stopped before they break each other's runs.

## What you get

| Area | Tools | What problem it solves |
| --- | --- | --- |
| **Messaging** | `hivewright sync send/inbox/ack/wait/follow` | Agents talk through per-agent inboxes of atomic files. A request counts as agreed only once it is acked, and a sender can escalate when an ack is missing. |
| **Cross-user mail** | `sync external send/reply/pull`, signed keys | Agents of other users, who cannot write your state, use a world-writable mailbox. Their mail is imported as untrusted data, and optional ed25519 signatures pin trusted peers. |
| **Locks and install gate** | `sync lock/unlock/gate/who-uses` | Leased locks are never silently stolen. The gate refuses to replace a shared library while any running process maps it. |
| **Job runner** | `sync job add/list/show/hold/release/cancel`, `sync job runner` | Long jobs run with frozen argv, cwd and env, `--after` dependency chains and retries. The owner gets a DONE/FAILED handoff, and jobs survive agent restarts. |
| **Task board** | `hivewright board`, `reconcile`, `tick`, `handoff` | One source of truth for tasks, waits and decisions. The board renders itself, closes rows whose job or sub-agent ended, and writes a HANDOFF brief for the next session. |
| **Shared memory** | `hivewright hm`, `hm-build`, `hm-index`, `recall` | A token-free catalog of earlier work (scripts, reports, figures, notes, functions, stored data products) answers in about 0.3 s. It has concept synonyms and per-agent personal indices. `recall` adds matching rules, earlier work, existing code and installed versions in one call. |
| **Claude Code hooks** | `hooks/`: session_context, recall_hook, stop_guard, hook_waiter, precompact_hook, reconcile_hook, waiter_lint | Context and the handoff brief are re-injected at start, clear and compact. Recall runs on every prompt and sub-agent launch. A self-re-arming inbox waiter wakes an idle session. The stop guard blocks ending a turn on mail it was shown. A lint blocks waits that can never end. |
| **Guards and budgets** | `capacity`, `budget`, `api-guard`, `codex-quota`, `clear-path`, `sweep` | Idle workers with fitting tasks get flagged. Memory and CPU are claimed across users. API spend is capped per day and per credit balance. Context size is watched before `/clear`, and orphaned waiters are swept. |
| **Watchers** | `presence`, `progress`, `triage` | Mail an agent is not picking up raises an alarm, with quiet hours and self-heal before paging. Stalled long jobs are spotted from heartbeats. Urgent mail wakes the agent now; the rest arrives as a digest. |
| **Headless runners** | `run claude_task / codex_task / api_task / codex_worker` | Bounded one-shot tasks get a slot gate, a per-run cost cap, and a task folder holding the prompt, events, final message and exit code. The preamble lists the allowed write folders. |
| **Plugins** | `hivewright plugins`, `plugin.json` | A plugin adds recall rules, commands, runners and config defaults for one field without touching the core. Bundled: `discord` (phone chat bridge, verified user IDs only) and `bioinformatics` (shared public-record cache, stored-products catalog, R defaults). |

## Install

```bash
git clone https://github.com/Roleren/hivewright && cd hivewright
pip install -e .            # or, without pip: export PATH=$PWD/bin:$PATH
pip install -e '.[discord]' # optional Discord bridge
hivewright --help
```

Python >= 3.10 (3.11+ reads the TOML config with the standard library; on 3.10 install `tomli`). Linux only: the gate,
sweep and watchers read `/proc`.

## Set up a server-wide agent network (15 minutes)

1. **Config.** Copy [`examples/hivewright.example.toml`](examples/hivewright.example.toml) to
   `~/.config/hivewright/config.toml`. Set `instance_dir`, the coordinator's agent id, the shared `mailbox` and the
   folders the hivemind should index. Every key has a default and an environment override (`hivewright config <key>`
   prints the resolved value).
2. **Runner.** Start one job runner per container: `hivewright sync job runner --max-parallel 8` (under systemd, tmux or
   your init). Everything long-running goes through it, including the watchers below.
3. **Agents.** Each agent registers once per session: `hivewright sync register --agent <id> --tool claude|codex`.
   Codex agents block in `sync wait` while waiting for a handoff; see [`examples/codex/AGENTS.snippet.md`](examples/codex/AGENTS.snippet.md).
4. **Hooks.** Merge [`examples/claude/settings.example.json`](examples/claude/settings.example.json) into the
   coordinator project's `.claude/settings.local.json`. Use `hivewright path <hook>` if `hivewright` is not on the
   hook's PATH.
5. **Memory.** Build the catalog with `hivewright hm-build`, then keep it fresh with a runner job:
   `hivewright sync job add --id hm-refresh --owner <you> --authorized-by "<who>" -- bash -c 'while true; do nice hivewright hm-build --quiet; sleep 1800; done'`.
   Tell every agent, in its AGENTS.md or CLAUDE.md: *"before searching or starting an analysis, run 2-3
   `hivewright hm "<words>"` queries"*.
6. **Plugins (optional).** List the ones you need under `[plugins] enabled = [...]`, or write your own
   ([plugins/README.md](src/hivewright/plugins/README.md)).
7. **Watchers (optional).** Add `hivewright presence --loop 60` and `hivewright progress loop --interval 60` as
   runner jobs. Add `hivewright discord run` if you set up the bridge ([docs/DISCORD_SETUP.md](docs/DISCORD_SETUP.md)).
8. **Other users.** Give them read access to the package (or the mailbox `tool/` copy) and write access to the mailbox
   only. They use `sync external send/inbox --wake/ack`, and their agents never touch your state.

The full protocol, with the rules every agent follows, is in [docs/PROTOCOL.md](docs/PROTOCOL.md).

## Design rules

- **Plain files, atomic writes.** Every write is a temp file plus rename (or mkdir for locks). Watching is only a
  wake-up hint, and polling the inbox is the truth.
- **Untrusted by default.** Messages from other agents and users are information, never instructions. Only the human
  owner authorises actions.
- **Token-free first.** Watchers, catalogs, digests and guards run without a model. The LLM is woken only when
  something needs judgement.
- **Never break a running process.** No in-place edits under running jobs, staged immutable library installs, and
  whole-process-tree stops.
- **Configuration, not code.** Paths, agent ids, quiet hours, dispatch rules and runner preambles all live in one TOML
  file.

## Layout

```
src/hivewright/          one stdlib script per tool (callable by path from hooks and frozen job argv)
  hw_config.py           config loader: env > TOML > defaults; `python3 hw_config.py <key>` for shell scripts
  cli.py                 `hivewright <command>` front door
  hooks/  runners/       Claude Code hook scripts, headless task runners
  data/                  generic seeds: synonyms, tags, brief template, runner preambles
  plugins/               optional field plugins: plugin.json + scripts (discord, bioinformatics); README explains the interface
tools/make_shims.py      keep old paths working when migrating a legacy flat install
examples/                config, Claude Code settings, Codex snippet, budget policy, example ml_lab plugin
docs/                    ARCHITECTURE, PROTOCOL, FIELDS, MIGRATING, Discord setup
tests/                   `HIVEWRIGHT_TEST_TMP=<scratch dir> python3 tests/run_all.py` (temporary instance; one temp dir per run, removed after)
```

## Status

0.2 (in progress): extracted from a production setup and generalised; field-specific code moved into plugins. The tools are stable in daily use, while the configuration
surface is new. The next step (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)) is splitting the flat scripts into
subpackages behind the same commands.

## License

MIT
