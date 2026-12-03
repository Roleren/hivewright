"""Settings and secrets. The token never lives in the shared workspace: ~/.config/agent_discord/ (0700), token file 0600."""
import json, os, pathlib, sys

_PKG = pathlib.Path(__file__).resolve().parents[3]          # src/hivewright
sys.path.insert(0, str(_PKG))
import hw_config as C  # noqa: E402

CONFIG_DIR = pathlib.Path(os.environ.get("AGENT_DISCORD_CONFIG", "~/.config/agent_discord")).expanduser()
TOKEN_FILE = CONFIG_DIR / "token"
SETTINGS_FILE = CONFIG_DIR / "settings.json"
AGENT_SYNC = _PKG / "agent_sync.py"
STATE = pathlib.Path(C.STATE_DIR) / "discord"
OUTBOX, SENT, LOG = STATE / "outbox", STATE / "sent", STATE / "bot.log"
# private ledger of accepted Discord messages (container-local, 0600): the shared agent_sync inbox is writable by every
# agent and container that mounts the shared tree, so a "discord-owner" inbox message is only trusted if it is in here
LEDGER = CONFIG_DIR / "received.jsonl"
DEFAULTS = {"allowed_user_ids": [], "dm_user_id": None, "channel_id": None,
            "agent": C.COORDINATOR, "sender": C.OWNER_DISCORD_SENDER}


def ensure_dirs():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(CONFIG_DIR, 0o700)
    for d in (OUTBOX, SENT):
        d.mkdir(parents=True, exist_ok=True)


def load_settings():
    s = dict(DEFAULTS)
    if SETTINGS_FILE.exists():
        s.update(json.loads(SETTINGS_FILE.read_text()))
    s["allowed_user_ids"] = [int(x) for x in s["allowed_user_ids"]]
    return s


def save_settings(s):
    ensure_dirs(); SETTINGS_FILE.write_text(json.dumps(s, indent=2) + "\n"); os.chmod(SETTINGS_FILE, 0o600)


def read_token():
    if not TOKEN_FILE.exists():
        raise SystemExit("no bot token: run `python -m agent_discord setup --token-file <file>` (see README.md)")
    return TOKEN_FILE.read_text().strip()
