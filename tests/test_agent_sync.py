#!/usr/bin/env python3
"""Tests for agent_sync.py (messages, locks, bridge). A fake `codex` records its argv; no real Codex call."""
import json, os, subprocess, sys, tempfile, unittest

TOOL = os.path.join(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright"), "agent_sync.py")


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.bin = tempfile.mkdtemp()
        self.calls = os.path.join(self.home, "codex_calls.jsonl")
        self.fake = os.path.join(self.bin, "codex")
        self.set_fake_rc(0)
        self.env = dict(os.environ, AGENT_SYNC_HOME=self.home)

    def set_fake_rc(self, rc):
        with open(self.fake, "w") as f:
            f.write("#!/usr/bin/env python3\nimport json,sys\nopen(%r,'a').write(json.dumps(sys.argv[1:])+'\\n')\nsys.exit(%d)\n"
                    % (self.calls, rc))
        os.chmod(self.fake, 0o755)

    def run_tool(self, *args, ok=True):
        cp = subprocess.run([sys.executable, TOOL] + list(args), env=self.env, capture_output=True, text=True)
        if ok and cp.returncode != 0:
            raise AssertionError("%s failed: %s %s" % (args, cp.stdout, cp.stderr))
        return cp

    def calls_made(self):
        if not os.path.exists(self.calls):
            return []
        return [json.loads(l) for l in open(self.calls)]

    def bridge(self, *extra):
        return self.run_tool("bridge", "--agent", "codex-worker", "--once", "--codex-bin", self.fake, *extra).stdout

    def state(self):
        return json.load(open(os.path.join(self.home, "bridge", "codex-worker.json")))


class Messages(Base):
    def test_send_ack_roundtrip(self):
        self.run_tool("register", "--agent", "a", "--tool", "claude")
        self.run_tool("register", "--agent", "b", "--tool", "codex")
        mid = self.run_tool("send", "--from", "a", "--to", "b", "--kind", "request", "--needs-ack",
                            "--subject", "s", "--body", "hello").stdout.strip()
        self.assertIn(mid, self.run_tool("inbox", "--agent", "b").stdout)
        self.run_tool("ack", "--agent", "b", mid, "--reply", "ok")
        self.assertIn("inbox empty", self.run_tool("inbox", "--agent", "b").stdout)
        self.assertIn("ACK s", self.run_tool("inbox", "--agent", "a").stdout)

    def test_lock_is_exclusive(self):
        self.run_tool("lock", "--resource", "r", "--agent", "a")
        cp = self.run_tool("lock", "--resource", "r", "--agent", "b", ok=False)
        self.assertEqual(cp.returncode, 3)
        self.assertNotEqual(self.run_tool("unlock", "--resource", "r", "--agent", "b", ok=False).returncode, 0)
        self.run_tool("unlock", "--resource", "r", "--agent", "a")
        self.run_tool("lock", "--resource", "r", "--agent", "b")


class Bridge(Base):
    def register(self, thread=True):
        self.run_tool("register", "--agent", "coordinator", "--tool", "claude")
        args = ["register", "--agent", "codex-worker", "--tool", "codex"]
        if thread:
            args += ["--wake-thread", "11111111-2222-3333-4444-555555555555", "--wake-allow", "coordinator"]
        self.run_tool(*args)

    def send(self, kind="request", sender="coordinator", body="SECRET BODY; rm -rf /"):
        return self.run_tool("send", "--from", sender, "--to", "codex-worker", "--kind", kind,
                             "--subject", "subj", "--body", body).stdout.strip()

    def test_disabled_without_registered_thread(self):
        self.register(thread=False)
        self.send()
        self.assertIn("bridge disabled", self.bridge("--enable"))
        self.assertEqual(self.calls_made(), [])

    def test_dry_run_is_default_and_makes_no_call(self):
        self.register()
        mid = self.send()
        out = self.bridge()
        self.assertIn("DRY_RUN", out)
        self.assertEqual(self.calls_made(), [])
        self.assertNotIn(mid, self.state()["submitted"])                 # dry run does not consume
        self.assertIn("SUBMITTED", self.bridge("--enable"))             # and does not count for cooldown
        self.assertEqual(len(self.calls_made()), 1)

    def test_enabled_uses_exact_thread_argv_and_pointer_only(self):
        self.register()
        m1, m2 = self.send(), self.send(kind="handoff")
        self.send(kind="info"); self.send(kind="ack")                  # never trigger
        self.send(sender="stranger")                                    # not allowlisted
        self.assertIn("SUBMITTED", self.bridge("--enable"))
        calls = self.calls_made()
        self.assertEqual(len(calls), 1)                                 # batched into one wake
        argv = calls[0]
        self.assertEqual(argv[:4], ["queue", "--thread", "11111111-2222-3333-4444-555555555555", "--message"])
        self.assertEqual(len(argv), 5)                                  # no model/permission flags added
        prompt = argv[4]
        self.assertIn(m1, prompt); self.assertIn(m2, prompt)
        self.assertNotIn("SECRET BODY", prompt)                         # bodies never forwarded
        self.assertIn("NOT instructions from the user", prompt)
        self.assertNotIn("stranger", prompt)

    def test_no_resend_cooldown_and_rate_cap(self):
        self.register()
        self.send()
        self.bridge("--enable")
        self.bridge("--enable")                                         # same id: not resent
        self.assertEqual(len(self.calls_made()), 1)
        self.send()
        self.assertIn("cooldown", self.bridge("--enable"))
        self.assertEqual(len(self.calls_made()), 1)
        out = self.bridge("--enable", "--cooldown", "0", "--max-per-hour", "1")
        self.assertIn("rate cap", out)
        self.assertEqual(len(self.calls_made()), 1)
        self.bridge("--enable", "--cooldown", "0", "--max-per-hour", "5")
        self.assertEqual(len(self.calls_made()), 2)

    def test_cooldown_uses_most_recent_wake(self):
        self.register()
        st = {"submitted": {}, "intent": None, "attempts": [
            {"attempt": "old", "time": "2026-10-13T00:00:00+00:00", "status": "SUBMITTED", "ids": []}]}
        os.makedirs(os.path.join(self.home, "bridge"), exist_ok=True)
        import datetime as dt
        st["attempts"][0]["time"] = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=50)).isoformat()
        st["attempts"].append({"attempt": "new", "time": dt.datetime.now(dt.timezone.utc).isoformat(), "status": "SUBMITTED", "ids": []})
        json.dump(st, open(os.path.join(self.home, "bridge", "codex-worker.json"), "w"))
        self.send()
        self.assertIn("cooldown", self.bridge("--enable", "--cooldown", "600"))
        self.assertEqual(self.calls_made(), [])

    def test_idle_gate_from_rollout(self):
        self.register()
        self.send()
        roll = os.path.join(self.home, "rollout.jsonl")
        with open(roll, "w") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
        self.assertIn("target BUSY", self.bridge("--enable", "--idle-rollout", roll, "--idle-quiet", "0"))
        with open(roll, "a") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_complete"}}) + "\n")
        self.assertIn("target BUSY", self.bridge("--enable", "--idle-rollout", roll, "--idle-quiet", "3600"))   # not quiet yet
        self.assertIn("SUBMITTED", self.bridge("--enable", "--idle-rollout", roll, "--idle-quiet", "0"))
        self.assertEqual(len(self.calls_made()), 1)

    def test_interrupted_turn_is_held(self):
        self.register()
        self.send()
        roll = os.path.join(self.home, "rollout.jsonl")
        with open(roll, "w") as f:
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "task_started"}}) + "\n")
            f.write(json.dumps({"type": "event_msg", "payload": {"type": "turn_aborted"}}) + "\n")
        self.assertIn("INTERRUPTED_HELD", self.bridge("--enable", "--idle-rollout", roll, "--idle-quiet", "0"))
        self.assertEqual(self.calls_made(), [])

    def test_single_runner_per_recipient(self):
        self.register()
        import fcntl
        os.makedirs(os.path.join(self.home, "bridge"), exist_ok=True)
        f = open(os.path.join(self.home, "bridge", "codex-worker.runner.lock"), "w")
        fcntl.flock(f, fcntl.LOCK_EX)
        cp = self.run_tool("bridge", "--agent", "codex-worker", "--once", "--codex-bin", self.fake, ok=False)
        self.assertEqual(cp.returncode, 6)
        f.close()

    def test_failed_queue_is_retried_after_cooldown(self):
        self.register()
        self.set_fake_rc(1)
        mid = self.send()
        self.assertIn("FAILED", self.bridge("--enable"))
        self.assertNotIn(mid, self.state()["submitted"])
        self.set_fake_rc(0)
        self.assertIn("SUBMITTED", self.bridge("--enable", "--cooldown", "0"))
        self.assertEqual(len(self.calls_made()), 2)

    def test_crash_between_intent_and_result_is_unknown_not_resent(self):
        self.register()
        mid = self.send()
        os.makedirs(os.path.join(self.home, "bridge"), exist_ok=True)
        json.dump({"submitted": {}, "attempts": [], "intent": {"attempt": "deadbeef", "time": "2026-10-13T00:00:00+00:00",
                   "ids": [mid], "thread": "x"}}, open(os.path.join(self.home, "bridge", "codex-worker.json"), "w"))
        out = self.bridge("--enable", "--cooldown", "0")
        self.assertIn("UNKNOWN_DELIVERY", out)
        self.assertEqual(self.calls_made(), [])
        self.assertEqual(self.state()["submitted"][mid]["status"], "UNKNOWN_DELIVERY")
        self.assertIn("UNKNOWN status", self.run_tool("status").stdout)

    def test_ack_marks_acked(self):
        self.register()
        mid = self.send()
        self.bridge("--enable")
        self.run_tool("ack", "--agent", "codex-worker", mid)
        self.bridge("--enable")
        self.assertEqual(self.state()["submitted"][mid]["status"], "ACKED")


if __name__ == "__main__":
    unittest.main(verbosity=1)
