"""hivewright configuration: one TOML file instead of hardcoded paths.

Lookup order for every value: environment variable (the historical names are kept, so existing launchers and tests
still work) > config file > built-in default.

Config file: $HIVEWRIGHT_CONFIG, else ./hivewright.toml, else ~/.config/hivewright/config.toml.
See examples/hivewright.example.toml for every key.
"""
import os

try:
    import tomllib
except ModuleNotFoundError:          # Python < 3.11: config file support needs `pip install tomli`
    try:
        import tomli as tomllib       # type: ignore
    except ModuleNotFoundError:
        tomllib = None

PKG = os.path.dirname(os.path.abspath(__file__))
_CACHE = None


def config_file():
    for p in (os.environ.get("HIVEWRIGHT_CONFIG"), os.path.join(os.getcwd(), "hivewright.toml"),
              os.path.expanduser("~/.config/hivewright/config.toml")):
        if p and os.path.isfile(p):
            return p
    return None


def load():
    global _CACHE
    if _CACHE is None:
        _CACHE = {}
        p = config_file()
        if p and tomllib is not None:
            with open(p, "rb") as f:
                _CACHE = tomllib.load(f)
    return _CACHE


def get(section, key, default=None, env=None):
    """Value of [section].key; `env` (a name or a list of names) overrides it. Order: env > config file > the
    config_defaults of enabled plugins > `default`."""
    for e in ([env] if isinstance(env, str) else (env or [])):
        if os.environ.get(e):
            return os.environ[e]
    v = load().get(section, {})
    if key in v:
        return v[key]
    for m in plugins():
        pd = m.get("config_defaults", {}).get(section, {})
        if key in pd:
            return pd[key]
    return default


# ---- plugins -----------------------------------------------------------------------------------------------------
# A plugin is a folder with a plugin.json manifest (see plugins/README.md). Enabled with [plugins] enabled = ["name"]
# in the config; searched in the package's plugins/ folder and in [plugins] dirs. The core never imports plugin code:
# plugins add recall rules, CLI commands, runners, config defaults and hivemind tuning declaratively, and ship their
# own scripts, which are run as separate processes.
_PLUGINS = None


def plugins():
    """Manifests of the enabled plugins (each with '_dir'), in the order of [plugins].enabled."""
    global _PLUGINS
    if _PLUGINS is None:
        import json
        _PLUGINS = []
        sec = load().get("plugins", {})
        names = os.environ["HIVEWRIGHT_PLUGINS"].split(",") if os.environ.get("HIVEWRIGHT_PLUGINS") else sec.get("enabled", [])
        dirs = [os.path.join(PKG, "plugins")] + [os.path.expanduser(d) for d in sec.get("dirs", [])]
        for n in names:
            n = n.strip()
            for d in dirs:
                f = os.path.join(d, n, "plugin.json")
                if n and os.path.isfile(f):
                    try:
                        m = json.load(open(f))
                    except (OSError, ValueError):
                        continue
                    m["_dir"] = os.path.dirname(f); m.setdefault("name", n)
                    _PLUGINS.append(m); break
    return _PLUGINS


def plugin_script(rel):
    """Absolute path of a script shipped by an enabled plugin (rel is relative to the plugin folder), or ''."""
    for m in plugins():
        p = os.path.join(m["_dir"], rel)
        if os.path.exists(p):
            return p
    return ""


def path(section, key, default, env=None):
    v = get(section, key, default, env)
    return os.path.expanduser(v) if isinstance(v, str) else v


# ---- paths -------------------------------------------------------------------------------------------------------
WORKSPACE = path("paths", "workspace", "~", "HIVEWRIGHT_WORKSPACE")          # root shown as ~sw in hook output
# instance_dir holds everything one installation owns: state/ (inboxes, locks, jobs, logs), TODO/ boards,
# HANDOFF.md, ops/ (task board), task folders of the headless runners. Code never lives there.
INSTANCE = path("paths", "instance_dir", "~/.local/share/hivewright", "HIVEWRIGHT_HOME")
STATE_DIR = path("paths", "state_dir", os.path.join(INSTANCE, "state"), "AGENT_SYNC_HOME")
MAILBOX = path("paths", "mailbox", "", "AGENT_SYNC_EXTERNAL")                # world-writable cross-user mailbox
MAILBOX_CANDIDATES = get("paths", "mailbox_candidates", [])                  # other mount spellings of the mailbox
# legacy installs kept their keys in ~/.agent_sync_keys: used when present and nothing else is configured
KEYDIR = path("paths", "keydir", "~/.agent_sync_keys" if os.path.isdir(os.path.expanduser("~/.agent_sync_keys"))
              else "~/.config/hivewright/keys", "AGENT_SYNC_KEYDIR")
HIVEMIND_DIR = path("paths", "hivemind_dir", os.path.join(STATE_DIR, "hivemind"), "HM_HOME")
OPS_DIR = path("paths", "ops_state", os.path.join(STATE_DIR, "ops"), "OPS_STATE")
DIGEST = path("paths", "digest", os.path.join(STATE_DIR, "digest.json"), "HW_DIGEST")
TODO_DOC_SCRIPT = path("paths", "todo_doc_script", "", "TICK_DOC_SCRIPT")
GUARD_LOG = path("paths", "mem_guard_log", "", "HW_GUARD_LOG")
USAGE_SCRIPT = path("paths", "usage_script", "", "HW_USAGE_SCRIPT")
API_DIR = path("paths", "api_dir", "~/.config/claude_api", "CLAUDE_API_DIR")
CLAUDE_PROJECTS = path("paths", "claude_projects", "~/.claude/projects", "HW_CLAUDE_PROJECTS")
PROJECT_DIR = path("paths", "project_dir", os.getcwd(), "CLEAR_PROJECT")   # the coordinator's Claude Code project
PIPELINE_SESSION_GLOBS = get("paths", "pipeline_session_globs", [])          # progress_watch: extra stage logs


def project_key(p=None):
    """Claude Code's transcript folder name for a project directory (/a/b_c -> -a-b-c)."""
    p = os.path.abspath(p or PROJECT_DIR)
    return "".join(c if c.isalnum() or c == "-" else "-" for c in p)


PROJECT_KEY = get("paths", "project_key", "", "CAP_PROJECT_KEY") or project_key()
MEMORY_DIR = path("paths", "memory_dir", os.path.join(CLAUDE_PROJECTS, PROJECT_KEY, "memory"), "HW_MEMORY_DIR")

# ---- people and agents -------------------------------------------------------------------------------------------
COORDINATOR = get("agents", "coordinator", "coordinator", "HW_COORDINATOR")  # the main agent the tools serve
OWNER = get("agents", "owner", "owner", "HW_OWNER")                          # the human who authorises work
OWNER_NAME = get("agents", "owner_name", "Owner", "HW_OWNER_NAME")           # display name on boards ("waiting on X")
OWNER_ALIASES = {x.lower() for x in [OWNER, OWNER_NAME] + list(get("agents", "owner_aliases", []))}
OWNER_DISCORD_SENDER = get("agents", "owner_discord_sender", "discord-owner", "HW_OWNER_DISCORD")
REMOTE_WORKER = get("agents", "remote_worker", "remote-claude", "HW_REMOTE_WORKER")   # external worker agent (mail)
RETIRED = get("agents", "retired", [])
CODEX_LABEL = get("agents", "codex_label", "codex-owner")                # board owner label of the owner's Codex
TIMEZONE = get("agents", "owner_timezone", "Europe/Oslo", "HW_TZ")           # quiet hours / weekends

# ---- recall ------------------------------------------------------------------------------------------------------
RULE_GLOBS = get("recall", "rule_globs", ["~/.claude/skills/*/SKILL.md", "AGENTS.md"])
CODE_ROOTS = get("recall", "code_roots", [])                                 # checkouts searched for fast versions
PACKAGES = get("recall", "packages", [])                                     # names that trigger the VERSIONS section
EXCLUDE_RE = get("hivemind", "exclude_regex", r"token|secret|key|credential|oauth|\.cache|\.ssh")

# ---- mounts ------------------------------------------------------------------------------------------------------
# The same shared directory may be mounted at different prefixes in different containers, e.g.
#   mount_aliases = [["/srv/shared", "~/shared"]]
MOUNT_ALIASES = [[os.path.expanduser(x) for x in grp] for grp in get("paths", "mount_aliases", [])]


def alt_mount_paths(p):
    """Other spellings of path `p` under the configured mount aliases."""
    out = []
    for grp in MOUNT_ALIASES:
        for a in grp:
            if p.startswith(a.rstrip("/") + "/"):
                out += [b.rstrip("/") + p[len(a.rstrip("/")):] for b in grp if b != a]
    return out


_SHELL_KEYS = {"instance": "INSTANCE", "state_dir": "STATE_DIR", "mailbox": "MAILBOX", "hivemind_dir": "HIVEMIND_DIR",
               "coordinator": "COORDINATOR", "owner": "OWNER", "memory_dir": "MEMORY_DIR", "keydir": "KEYDIR",
               "code_dir": "PKG", "ops_dir": "OPS_DIR", "config_file": None}

def _main():                     # shell hooks: `python3 hw_config.py state_dir` prints one resolved value
    import sys
    k = sys.argv[1] if len(sys.argv) > 1 else ""
    if k == "preamble":          # hw_config.py preamble <kind> <id> <out> [writes] [maxusd]
        a = sys.argv[2:] + ["", ""]
        sys.stdout.write(render_preamble(*a[:5]))
        return
    if k not in _SHELL_KEYS:
        sys.exit("usage: hw_config.py " + "|".join(_SHELL_KEYS))
    v = config_file() if k == "config_file" else globals()[_SHELL_KEYS[k]]
    if k == "mailbox" and not v:
        v = os.path.join(STATE_DIR, "mailbox")
    print(v or "")


# ---- headless task runners (runners/*.sh) ------------------------------------------------------------------------
# Prompt preamble = <preamble_dir>/common.md + <preamble_dir>/<kind>.md (falls back to the package's data/preambles/).
# Put site rules (protected data paths, resource wrappers, data-access rules) into your own preamble_dir.
PREAMBLE_DIR = path("runners", "preamble_dir", "", "HW_PREAMBLE_DIR")


def render_preamble(kind, task_id, out, writes="", maxusd=""):
    parts = []
    for name in ("common.md", kind + ".md"):
        for d in ([PREAMBLE_DIR] if PREAMBLE_DIR else []) + [os.path.join(PKG, "data", "preambles")]:
            f = os.path.join(d, name)
            if os.path.isfile(f):
                with open(f) as fh:
                    parts.append(fh.read())
                break
    txt = "".join(parts)
    for k, v in (("{ID}", task_id), ("{OUT}", out), ("{WRITE_DIRS}", writes), ("{MAXUSD}", str(maxusd)),
                 ("{COORDINATOR}", COORDINATOR), ("{OWNER}", OWNER)):
        txt = txt.replace(k, v)
    return txt + "\nTASK:\n"


# ---- hivemind (hm, hm_build, hm_index, recall, products_build) ----------------------------------------------------
# All catalog data (catalog.sqlite, notes.tsv, synonyms.tsv, tags.tsv, products.tsv, indices/, ...) lives in HIVEMIND_DIR.
# sources = [{path = "~/work", depth = 4, agent = "me"}, ...]   folders crawled into the master catalog
HM_SOURCES = get("hivemind", "sources", [])
# git_repos = [{path = "~/paper", agent = "paper", worktrees = "~/paper_worktrees", manuscript_dir = "manuscript",
#               scripts_dir = "scripts"}]   commits (kind commit), unmerged worktree files, figure legends (kind legend)
HM_GIT_REPOS = [({"path": r} if isinstance(r, str) else dict(r)) for r in get("hivemind", "git_repos", [])]
# func_roots = ["~/src/mypkg", {name = "other", path = "~/src/other"}]   R packages: one row per function in <path>/R
HM_FUNC_ROOTS = [({"path": r} if isinstance(r, str) else dict(r)) for r in get("hivemind", "func_roots", [])]
HM_BOARD_FILES = get("hivemind", "board_files", [])                          # globs of markdown task boards (kind board)
HM_MEMORY_DIR = path("hivemind", "memory_dir", MEMORY_DIR, "HM_MEMORY_DIR")   # agent memory notes (kind memory)
HM_TRANSCRIPTS_DIR = path("hivemind", "transcripts_dir", os.path.join(CLAUDE_PROJECTS, PROJECT_KEY), "HM_TRANSCRIPTS_DIR")
HM_EXCLUDE_TEXT_RE = get("hivemind", "exclude_text_regex", "")               # rows whose title/body match are dropped
HM_SHARED_ROOT = path("hivemind", "shared_root", "", "HM_SHARED_ROOT")        # stored as @shared/ in personal indices
HM_PREFER_PATHS = get("hivemind", "prefer_paths", None)                      # path substrings ranked +1 (default: git_repos)
HM_DEMOTE_RE = get("hivemind", "demote_path_regex", r"_copy|/archive|_snapshot|\.bak")   # path regex ranked -1
HM_WORKTREE_AGENTS = get("hivemind", "worktree_agents", [])                  # worktree name prefixes -> agent label
# Optional Drive / plan-doc listing: a shell command (run with HM_HOME set, cwd = HIVEMIND_DIR) that writes drive.tsv
# (id, name, mimeType, parent, modified, ...) and optionally plan_doc.txt. Only used with `hm --build --drive`.
HM_DRIVE_CMD = get("hivemind", "drive_cmd", "")
HM_DRIVE_ROOT_NAME = get("hivemind", "drive_root_name", "drive")
HM_DRIVE_ROOT_URL = get("hivemind", "drive_root_url", "")
HM_PLAN_DOC_TITLE = get("hivemind", "plan_doc_title", "Plan document")
HM_PLAN_DOC_URL = get("hivemind", "plan_doc_url", "")
# Stored data products (products_build.py): nothing happens unless products_root is set.
HM_PRODUCTS_ROOT = path("hivemind", "products_root", "", "HM_PRODUCTS_ROOT")
# product_scopes = {study = [["label", "glob relative to products_root"], ...], ...}; default: every subdirectory
HM_PRODUCT_SCOPES = get("hivemind", "product_scopes", {})
HM_PRODUCTS_RUN_REGEX = get("hivemind", "products_run_regex", "")             # sample/run ids replaced by <Run>
HM_PRODUCTS_PREFER_REGEX = get("hivemind", "products_prefer_regex", "")       # roots matching it give examples first
HM_PRODUCTS_R_PROBE = bool(get("hivemind", "products_r_probe", False))        # read rds/qs/fst headers via Rscript
RECALL_SITE_LIBS = get("recall", "site_libraries", [])                       # VERSIONS: installed-package folders (plugin default: R)
RECALL_STAGED_GLOBS = get("recall", "staged_lib_globs", [])                  # VERSIONS: staged libraries (<lib>/<pkg>)


def hm_data(name):
    """Path of a hivemind data file (in HIVEMIND_DIR)."""
    return os.path.join(HIVEMIND_DIR, name)


def hm_seed(name):
    """synonyms.tsv / tags.tsv: the HIVEMIND_DIR copy, else the generic example shipped in data/."""
    p = hm_data(name)
    if os.path.exists(p):
        return p
    b, e = os.path.splitext(name)
    return os.path.join(PKG, "data", f"{b}.example{e}")


if __name__ == "__main__":
    _main()
