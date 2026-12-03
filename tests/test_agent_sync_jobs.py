#!/usr/bin/env python3
"""Tests for the job queue: dependencies, completion/failure handoff messages, retries, blocking, cancel."""
import glob, json, os, subprocess, sys, tempfile, time, unittest

TOOL = os.path.join(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright"), "agent_sync.py")


class Jobs(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(); self.work = tempfile.mkdtemp()
        self.env = dict(os.environ, AGENT_SYNC_HOME=self.home)

    def tool(self, *args, ok=True):
        cp = subprocess.run([sys.executable, TOOL] + list(args), env=self.env, capture_output=True, text=True)
        if ok and cp.returncode:
            raise AssertionError("%s: %s %s" % (args, cp.stdout, cp.stderr))
        return cp

    def add(self, jid, *argv, extra=()):
        return self.tool("job", "add", "--id", jid, "--owner", "codex-worker", "--cwd", self.work,
                         "--authorized-by", "test", *extra, "--", *argv)

    def job(self, jid):
        return json.load(open(os.path.join(self.home, "jobs", jid + ".json")))

    def run_until(self, done, steps=40):
        for _ in range(steps):
            self.tool("job", "runner", "--once", "--max-parallel", "2")
            if done():
                return
            time.sleep(0.25)
        raise AssertionError("timeout")

    def inbox(self, agent="codex-worker"):
        return [json.load(open(f)) for f in sorted(glob.glob(os.path.join(self.home, "inbox", agent, "new", "*.json")))]


    def test_service_exempt_from_max_parallel(self):
        self.add("w1", sys.executable, "-c", "import time; time.sleep(3)")
        self.add("w2", sys.executable, "-c", "import time; time.sleep(3)")
        self.add("progress-watch", sys.executable, "-c", "print('svc')")
        for _ in range(2):
            self.tool("job", "runner", "--once", "--max-parallel", "2")
        self.assertEqual(self.job("w1")["status"], "running"); self.assertEqual(self.job("w2")["status"], "running")
        self.assertIn(self.job("progress-watch")["status"], ("running", "done"))

    def test_dependency_chain_and_done_message(self):
        self.add("a", sys.executable, "-c", "open('a.txt','w').write('1')")
        self.add("b", sys.executable, "-c", "import os; assert os.path.exists('a.txt'); print('b ran')", extra=("--after", "a"))
        self.run_until(lambda: self.job("b")["status"] == "done")
        self.assertEqual(self.job("a")["status"], "done")
        msgs = sorted(self.inbox(), key=lambda m: m["subject"])   # same-second ids: inbox order is not guaranteed
        self.assertEqual([m["subject"] for m in msgs], ["JOB a DONE", "JOB b DONE"])
        self.assertEqual(msgs[0]["from"], "agent-sync-jobs")
        self.assertIn("b ran", msgs[1]["body"])

    def test_retry_then_failed_and_dependent_blocked(self):
        self.add("bad", sys.executable, "-c", "import sys; sys.exit(3)", extra=("--retries", "1"))
        self.add("next", sys.executable, "-c", "print(1)", extra=("--after", "bad"))
        self.run_until(lambda: self.job("next")["status"] == "blocked")
        j = self.job("bad")
        self.assertEqual((j["status"], j["attempts"], j["exit_code"]), ("failed", 2, 3))
        subj = [m["subject"] for m in self.inbox()]
        self.assertIn("JOB bad FAILED (exit 3)", subj)
        self.assertTrue(any(s.startswith("JOB next BLOCKED") for s in subj))
        self.assertTrue(all(m["needs_ack"] for m in self.inbox()))

    def test_argv_is_not_a_shell_and_env_frozen(self):
        self.add("lit", sys.executable, "-c", "import sys,os; print(sys.argv[1], os.environ['X'])", "$(echo hi);rm",
                 extra=("--env", "X=frozen"))
        self.run_until(lambda: self.job("lit")["status"] == "done")
        self.assertIn("$(echo hi);rm frozen", open(self.job("lit")["log"]).read())

    def test_hold_release_cancel_and_single_runner(self):
        self.add("h", sys.executable, "-c", "print(1)", extra=("--hold",))
        self.tool("job", "runner", "--once")
        self.assertEqual(self.job("h")["status"], "held")
        self.tool("job", "release", "h", "--by", "test")
        self.add("long", sys.executable, "-c", "import time; time.sleep(60)")
        self.run_until(lambda: self.job("long")["status"] == "running")
        self.tool("job", "cancel", "long", "--by", "test")
        self.assertEqual(self.job("long")["status"], "cancelled")
        self.assertIn("runner", self.tool("job", "list").stdout)


if __name__ == "__main__":
    unittest.main()
