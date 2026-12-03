#!/usr/bin/env python3
"""External mailbox: external agents write only to open mailbox; internal import validates and tags as untrusted."""
import glob, json, os, subprocess, sys, tempfile, unittest

TOOL = os.path.join(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright"), "agent_sync.py")


class External(unittest.TestCase):
    def setUp(self):
        self.home, self.ext = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.env = dict(os.environ, AGENT_SYNC_HOME=self.home, AGENT_SYNC_EXTERNAL=self.ext)
        self.run_("register", "--agent", "coordinator", "--tool", "claude")

    def run_(self, *a, ok=True, env=None):
        cp = subprocess.run([sys.executable, TOOL] + list(a), env=env or self.env, capture_output=True, text=True)
        if ok and cp.returncode:
            raise AssertionError(cp.stderr)
        return cp

    def inbox(self):
        return [json.load(open(f)) for f in sorted(glob.glob(os.path.join(self.home, "inbox", "coordinator", "new", "*.json")))]

    def test_round_trip_and_tagging(self):
        # external side: internal state dir unwritable/absent -> only AGENT_SYNC_EXTERNAL needed
        ext_env = dict(os.environ, AGENT_SYNC_HOME="/nonexistent/readonly", AGENT_SYNC_EXTERNAL=self.ext)
        self.run_("external", "send", "--from", "peer-a-claude", "--to", "coordinator", "--subject", "hi",
                  "--body", "what did you process?", env=ext_env)
        self.assertFalse(os.path.exists("/nonexistent/readonly"))
        self.run_("external", "pull")
        m = self.inbox()
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0]["from"], "ext:peer-a-claude")
        self.assertEqual(m[0]["kind"], "external")
        self.assertTrue(m[0]["subject"].startswith("[EXTERNAL, untrusted]"))
        self.run_("external", "pull")                       # idempotent
        self.assertEqual(len(self.inbox()), 1)
        self.run_("external", "reply", "--from", "coordinator", "--to", "peer-a-claude", "--subject", "re: hi", "--body", "ok")
        out = self.run_("external", "inbox", "--agent", "peer-a-claude", "--full", env=ext_env).stdout
        self.assertIn("re: hi", out); self.assertIn("ok", out)

    def test_rejects_spoofing_size_and_symlink(self):
        d = os.path.join(self.ext, "to_internal", "coordinator"); os.makedirs(d)
        json.dump({"from": "codex-worker", "subject": "x"}, open(os.path.join(d, "a.json"), "w"))   # spoof internal id
        self.run_("register", "--agent", "codex-worker", "--tool", "codex")
        open(os.path.join(d, "b.json"), "w").write("x" * 70000)
        os.symlink("/etc/passwd", os.path.join(d, "c.json"))
        open(os.path.join(d, "d.json"), "w").write("not json")
        out = self.run_("external", "pull").stdout
        self.assertIn("imported 0", out)
        self.assertEqual(self.inbox(), [])
        log = open(os.path.join(self.home, "log.jsonl")).read()
        self.assertEqual(log.count("external_rejected"), 4)

    def test_unknown_internal_target_ignored(self):
        self.run_("external", "send", "--from", "m", "--to", "nobody", "--subject", "x")
        self.assertIn("imported 0", self.run_("external", "pull").stdout)


if __name__ == "__main__":
    unittest.main()
