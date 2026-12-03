"""Every test runs against a throw-away instance: no config file, temp instance/state dirs, nothing real touched."""
import atexit, os, shutil, sys, tempfile

# temp base for every test: HIVEWRIGHT_TEST_TMP (e.g. a data drive), else the system default (TMPDIR or /tmp)
if os.environ.get("HIVEWRIGHT_TEST_TMP"):
    os.makedirs(os.environ["HIVEWRIGHT_TEST_TMP"], exist_ok=True)
    tempfile.tempdir = os.environ["HIVEWRIGHT_TEST_TMP"]
    os.environ["TMPDIR"] = os.environ["HIVEWRIGHT_TEST_TMP"]     # subprocesses too
_TMP = tempfile.mkdtemp(prefix="hivewright-test-")
atexit.register(shutil.rmtree, _TMP, True)              # leave nothing behind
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
