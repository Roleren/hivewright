"""Every test runs against a throw-away instance: no config file, temp instance/state dirs, nothing real touched."""
import os, sys, tempfile

_TMP = tempfile.mkdtemp(prefix="hivewright-test-")
os.environ["HIVEWRIGHT_CONFIG"] = os.path.join(_TMP, "no-config.toml")      # does not exist -> built-in defaults
os.environ["HIVEWRIGHT_HOME"] = os.path.join(_TMP, "instance")
os.environ.setdefault("AGENT_SYNC_HOME", os.path.join(_TMP, "instance", "state"))
os.environ["AGENT_SYNC_EXTERNAL"] = os.environ.get("AGENT_SYNC_EXTERNAL") or os.path.join(_TMP, "mailbox")
os.environ["AGENT_SYNC_KEYDIR"] = os.environ.get("AGENT_SYNC_KEYDIR") or os.path.join(_TMP, "keys")
os.environ["HM_HOME"] = os.path.join(_TMP, "hivemind")
os.environ["HW_DIGEST"] = os.path.join(_TMP, "digest.json")
os.environ["HW_CLAUDE_PROJECTS"] = os.path.join(_TMP, "claude_projects")
os.environ["CLAUDE_API_DIR"] = os.path.join(_TMP, "claude_api")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright"))
