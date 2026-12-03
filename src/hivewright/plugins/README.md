# Plugins

The core of hivewright is domain-neutral. Anything that only makes sense in one field lives in a plugin: a folder
`plugins/<name>/` with a `plugin.json` manifest and the scripts it ships. The core never imports plugin code. A plugin
adds things declaratively, and its scripts run as separate processes (so a broken plugin cannot break messaging).

Enable plugins in the config (or `HIVEWRIGHT_PLUGINS=a,b`); add your own folders with `dirs`:

```toml
[plugins]
enabled = ["bioinformatics"]
dirs    = ["~/my_hivewright_plugins"]     # each holds <name>/plugin.json
```

`hivewright plugins` lists what is enabled and what each plugin adds.

## plugin.json

| key | effect |
| --- | --- |
| `name`, `description` | shown by `hivewright plugins` |
| `commands` | `{"cmd": {"script": "x.py", "help": "..."}}`: adds `hivewright cmd` (script path relative to the plugin folder, run with the same interpreter) |
| `runners` | `{"name": "x.sh"}`: adds `hivewright run name` |
| `recall_rules` | `[{"name", "trigger": regex, "flags": "i", "rule": text}]`: when the regex matches a prompt, an agent launch or a wake, the rule line is injected into the agent's context (use it to enforce "fetch X only through tool Y") |
| `config_defaults` | `{"section": {"key": value}}`: defaults used when the user config does not set the key (order: env > user config > plugin defaults > built-in) |
| `config_defaults.hivemind.prune_dirs` / `data_ext` | extra directory names the catalog skips and extra file extensions it treats as data |

Plugin scripts may `import hw_config` from the core folder (add `../..` of the plugin to `sys.path`, as the
bundled ones do) to read paths and settings.

## Bundled plugins

- `bioinformatics/`: shared source cache for GEO/SRA/PubMed records, stored-products catalog, R library gate defaults
  and the `run_r` runner.
- `discord/`: chat bridge (own `hivewright discord` command, optional dependency `discord.py`).
- `examples/plugins/ml_lab/` (sketch for ML labs, see docs/FIELDS.md): copy it into a folder listed in `[plugins] dirs`.
