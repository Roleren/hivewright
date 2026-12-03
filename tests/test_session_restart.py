#!/usr/bin/env python3
"""Regression test (2026-11-26, remote-claude restart): a message seen but not acked by one agent session must be surfaced
again after a restart (new pid / new session id), and stay quiet within the same session. Also: `send` to an external
agent lands in its external mailbox, not in a dead internal inbox.
Run: python3 tests/test_session_restart.py   (AGENT_SYNC_SRC=<dir> tests a staged copy of the scripts)"""
import json, os, shutil, subprocess, sys, tempfile, unittest

SRC = os.environ.get("AGENT_SYNC_SRC") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")


class SessionRestart(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="as_restart_")
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(os.path.join(self.bin, "state"))
        for f in ("agent_sync.py", "claude_wake_watch.py", "hw_config.py"):
            shutil.copy(os.path.join(SRC, f), self.bin)
        self.home = os.path.join(self.bin, "state"); self.ext = os.path.join(self.tmp, "mail")
        self.keys = os.path.join(self.tmp, "keys"); os.makedirs(self.ext)
        self.env = dict(os.environ, AGENT_SYNC_HOME=self.home, AGENT_SYNC_EXTERNAL=self.ext, AGENT_SYNC_KEYDIR=self.keys)
        self.S = os.path.join(self.bin, "agent_sync.py")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_s(self, *args, session=None, env=None, timeout=30):
        e = dict(self.env, **(env or {}))
        if session:
            e["AGENT_SYNC_SESSION"] = session
        return subprocess.run([sys.executable, self.S] + list(args), env=e, capture_output=True, text=True, timeout=timeout)

    # ---------------------------------------------------------------- external agents (agent_mail)
    def test_external_send_is_routed_and_unacked_reshown_after_restart(self):
        os.makedirs(os.path.join(self.ext, "to_external", "extbot"))
        self.run_s("register", "--agent", "boss", "--tool", "claude")
        r = self.run_s("send", "--from", "boss", "--to", "extbot", "--kind", "request", "--subject", "t103 start")
        self.assertEqual(r.returncode, 0, r.stderr)
        mid = r.stdout.strip()
        self.assertTrue(os.path.exists(os.path.join(self.ext, "to_external", "extbot", mid + ".json")))
        self.assertFalse(os.path.exists(os.path.join(self.home, "inbox", "extbot", "new", mid + ".json")))
        # session 1 sees it (one-shot wake), does not ack, keeps re-arming: no flood within the session
        r = self.run_s("external", "inbox", "--agent", "extbot", "--wake", "--poll", "0.2", session="claude:100:1")
        self.assertIn(mid, r.stdout); self.assertIn("t103 start", r.stdout)
        r = self.run_s("external", "inbox", "--agent", "extbot", "--new", session="claude:100:1")
        self.assertNotIn(mid, r.stdout)
        # restart: new pid -> shown again, marked as re-shown
        r = self.run_s("external", "inbox", "--agent", "extbot", "--wake", "--poll", "0.2", session="claude:200:5")
        self.assertIn(mid, r.stdout); self.assertIn("shown again", r.stdout)
        r = self.run_s("external", "inbox", "--agent", "extbot", "--new", session="claude:200:5")
        self.assertNotIn(mid, r.stdout)
        # acked -> a further restart stays quiet
        self.assertEqual(self.run_s("external", "ack", "--agent", "extbot", mid).returncode, 0)
        r = self.run_s("external", "inbox", "--agent", "extbot", "--new", session="claude:300:9")
        self.assertNotIn(mid, r.stdout)
        with open(os.path.join(self.ext, "presence", "extbot.json")) as f:
            pres = json.load(f)
        self.assertEqual(pres["session"], "claude:200:5")      # restart marker for presence_supervisor

    # ---------------------------------------------------------------- internal agents (hook waiter path)
    def watch(self, session, hook_sid="s-1", timeout=4):
        e = dict(self.env, AGENT_SYNC_SESSION=session, HOOK_SESSION_ID=hook_sid)
        p = subprocess.Popen([sys.executable, os.path.join(self.bin, "claude_wake_watch.py"), "bob", "1"], env=e,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            return p.communicate(timeout=timeout)[0]
        except subprocess.TimeoutExpired:             # still waiting in follow = nothing surfaced
            os.killpg(p.pid, 15)                      # also its follow child
            return p.communicate()[0]

    def test_internal_watcher_resurfaces_unacked_after_restart(self):
        self.run_s("register", "--agent", "bob", "--tool", "claude")
        mid = self.run_s("send", "--from", "boss", "--to", "bob", "--kind", "request", "--subject", "do x").stdout.strip()
        self.assertIn(mid, self.watch("claude:100:1"))           # first session sees it
        self.assertNotIn(mid, self.watch("claude:100:1"))        # re-armed in the same session: quiet
        self.assertNotIn(mid, self.watch("claude:100:1", hook_sid=""))   # missing hook input does not reset
        self.assertIn(mid, self.watch("claude:222:7"))           # restart (new pid): surfaced again
        self.assertIn(mid, self.watch("claude:222:7", hook_sid="s-2"))   # new Claude session id: surfaced again
        self.run_s("ack", "--agent", "bob", mid)
        self.assertNotIn(mid, self.watch("claude:333:8"))        # acked: quiet after another restart


if __name__ == "__main__":
    unittest.main(verbosity=2)
