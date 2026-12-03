# Migrating a legacy flat install without breaking anything

A typical older install is one folder that holds the scripts (`agent_sync.py`, `ops.py`, hooks ...) next to their live
`state/`, and many callers that use those paths directly:

- hook configs (`.claude/settings*.json`);
- frozen job argv in the runner;
- scripts and notes written by agents;
- agents of other users who run a copy of the tool.

Moving the files would break all of these. Instead:

1. **Keep the folder as the instance directory.** `instance_dir` points at the old folder, so `state/`, `TODO/`,
   `HANDOFF.md` and the task folders stay exactly where they are. Nothing in the state moves.
2. **Install the package somewhere stable**, readable by every container that calls the tools: a tagged checkout, not
   your development clone. If other containers mount the shared tree at a different prefix, put the package inside
   the shared tree and generate relative shims (`--relative`).
3. **Write a config** that reproduces the old behaviour (including `[plugins] enabled = [...]` for every field-specific
   tool the old install had, for example `bioinformatics` for `source_cache.py`, `products_build.py` and `run_r.sh`): agent ids, owner name and aliases, mailbox candidates, the
   key folder (old installs used `~/.agent_sync_keys`), dispatch regexes, hivemind sources and privacy patterns, and
   runner preambles.
4. **Generate shims** (files that moved into a plugin, such as `source_cache.py`, are found there automatically):
   `python3 tools/make_shims.py --legacy <old folder> --package <pkg>/src/hivewright --out /tmp/shims --env HIVEWRIGHT_HOME={here} --env HIVEWRIGHT_CONFIG=<config>`.
   Each shim runs the package file of the same name with the same argv and stdin. It also works when imported
   (`import agent_sync as A`).
5. **Test before cut-over.** Copy the old folder (code and tests, no state) to a scratch place, install the shims there
   and run the old test suite against them with a copy of the config pointed at the scratch folder. Differences show
   you which config keys are still missing.
6. **Cut over per file with an atomic rename.** Keep `X.pre_hivewright` as a copy, then `mv -f /tmp/shims/X X`. A
   rename gives the path a new inode: running bash loops keep reading their old file, and running Python processes have
   already compiled theirs. Never edit a running script in place.
7. **Restart long-running services one at a time**, through their owner, and confirm they report healthy. Hooks pick up
   the shims on their next event.
8. **Rollback** a file with `mv -f X.pre_hivewright X`.

State file names that changed in the package: the owner's activity stamps are now `state/owner_terminal_last.ts` and
`state/owner_discord_last.ts`. If an old install used a person's name for them, symlink the new names to the old
files so that old and new writers share one file.
