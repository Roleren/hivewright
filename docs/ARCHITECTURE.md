# Architecture

hivewright is a set of small, independent, standard-library Python and bash tools that share one **instance
directory** of plain files. Agents, hooks, the job runner and the agents of other users all call the same tools by
path, so there is no daemon to keep alive apart from the job runner. The model is woken only when something needs
judgement.

## Actors

| Actor | Talks to hivewright through |
| --- | --- |
| Coordinator agent (Claude Code, interactive) | hooks (SessionStart, UserPromptSubmit, PreToolUse, Stop, PreCompact, SubagentStop), `sync`, `board`, `hm` |
| Sub-agents of the coordinator | `brief` (task brief + RESULT.txt contract), recall injected at launch, `reconcile` closes their board rows |
| Codex agents | `sync inbox` at every turn, `sync wait` while waiting for a handoff, optional `sync bridge` wake |
| Headless tasks (`claude -p`, `codex exec`, API key) | `run claude_task / codex_task / api_task`: slot gate, cost guard, task folder, preamble with allowed writes |
| Agents of other users (other containers, read-only on your state) | the world-writable mailbox: `sync external send / inbox --wake / ack / status` |
| The human owner | Discord bridge (optional), the board's "waiting on" section, HANDOFF.md |
| Job runner (one per container) | starts queued jobs, records pid + kernel start time, sends DONE/FAILED handoffs, runs the watchers |

## Components

| Component | File(s) | Reads | Writes |
| --- | --- | --- | --- |
| Messaging, locks, gate, jobs, external mail, keys | `agent_sync.py` | state/, mailbox | state/inbox, locks, jobs, log.jsonl; mailbox/to_external |
| Task board | `ops.py` | ops/ (tsv store) | ops/, TODO/<coordinator>.md (generated) |
| Board reconciler | `reconcile.py`, `unit_failures.py` | jobs, sub-agent task folders, board | board rows (close/flag) |
| Status page / handoff | `tick.py`, `handoff.py`, `jobstat.py`, `state_line.py` | inbox, board, jobs, digest | HANDOFF.md, tick mark |
| Sub-agent briefs | `brief.py` | data/BRIEF_TEMPLATE.md (or instance prompts/) | <out>/BRIEF.md; checks RESULT.txt |
| hivemind catalog | `hm.py`, `hm_build.py`, `hm_index.py` | configured source folders, git repos, memory notes, transcripts | hivemind_dir (SQLite FTS5 + TSV) |
| recall | `recall.py`, `recall_hook.py` | rule files, catalog, code roots, installed versions | state/recall_seen (per-session dedup) |
| Wake path | `hooks/hook_waiter.sh` -> `wake_triage.py` (+ `wake_rules.py`), fallback `claude_wake_watch.py` | inbox | wake digest, auto-acks routine notices |
| Stop guard | `hooks/stop_guard.sh` + `capacity.py stop` | delivered-but-unacked mail, idle workers | exit 2 = keep working |
| Session context | `hooks/session_context.sh` | ROSTER, HANDOFF, presence, capacity, clear check, sweep | stdout -> model context |
| Guards | `capacity.py`, `api_guard.py`, `codex_quota.py`, `clear_path.py`, `waiter_lint.py`, `postclear_sweep.py` | board, jobs, ledgers, /proc | small state files; never kill outside their classes |
| Resource budget | `resource_budget.py` | claims dir (all users), /proc | claims, STATUS.md |
| Watchers | `presence_supervisor.py`, `progress_watch.py`, `job_reaper.py` | inboxes, presence files, job heartbeats, /proc | alerts (inbox, optionally Discord) |
| Bioinformatics plugin | `plugins/bioinformatics/` | HTTP (rate-limited shared record cache), products root | source_cache dir, products.tsv |
| Discord bridge (plugin) | `plugins/discord/agent_discord` | Discord gateway, outbox | inbox request from `discord-<owner>`, private ledger |

## Instance layout

```
<instance_dir>/                  ([paths].instance_dir)
  state/                         inboxes (new/done), agents, locks, jobs/<id>.json + .log, log.jsonl, watcher state
  ops/                           task board store (tasks, waits, decisions, events)
  TODO/<coordinator>.md          generated board
  HANDOFF.md, HANDOFF_NOTES.md   brief for the next session
  prompts/                       site templates (BRIEF_TEMPLATE.md, ROSTER.md)
  claude_tasks/ codex_tasks/ api_tasks/   headless task folders
<mailbox>/                       world-writable, sticky bit: to_internal/<agent>/, to_external/<agent>/, presence/, receipts/, tool/
<hivemind_dir>/                  catalog.sqlite, catalog.tsv, notes.tsv, synonyms.tsv, tags.tsv, indices/<agent>/
```

## Server-specific versus generic

Everything site-specific is configuration:

- **Paths**: instance, state, mailbox (plus mount aliases), keys, hivemind data, digest, Claude project.
- **Identities**: coordinator id, owner name and aliases, remote worker, retired agents, timezone.
- **Dispatch rules**: which board rows only the coordinator may do, and which workers fit which rows.
- **Runner preambles**: your protected data paths, resource wrappers and data-access rules.
- **hivemind sources and privacy**: source folders, git repos, function roots, exclude patterns for paths and row text.

Field-specific pieces live in **plugins** (`plugins/<name>/plugin.json`, see `plugins/README.md`). The core never imports
plugin code: a plugin declares recall rules, CLI commands, runners, config defaults and hivemind tuning, and its scripts
run as separate processes. The original deployment's bioinformatics parts (shared public-record cache, stored-products
catalog, R library defaults, R runner) are the bundled `bioinformatics` plugin; `docs/FIELDS.md` sketches others.

## Planned package split (0.2)

The flat layout is deliberate in 0.1: hooks, frozen job argv and other containers call tools by file path, and the
tools call each other the same way. 0.2 moves them into subpackages behind the same `hivewright <command>` names, with
the flat files kept as shims:

```
hivewright/core      (sync: messages, locks, jobs, mailbox, keys)
hivewright/board     (ops, reconcile, tick, handoff, brief)
hivewright/memory    (hm, recall)
hivewright/hooks     (claude code + codex integration)
hivewright/guards    (capacity, budget, api, quota, clear, sweep, waiter lint)
hivewright/watch     (presence, progress, triage, reaper)
hivewright/plugins   (discord, bioinformatics, your own)
```
