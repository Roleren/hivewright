#!/usr/bin/env python3
"""The `hivewright` front door and the legacy-path shims (tools/make_shims.py) run the same code as a direct call."""
import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
PKG = os.path.join(SRC, "hivewright")


class CLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = dict(os.environ, PYTHONPATH=SRC, HIVEWRIGHT_CONFIG=os.path.join(self.tmp, "none.toml"),
                        HIVEWRIGHT_HOME=os.path.join(self.tmp, "inst"), AGENT_SYNC_HOME=os.path.join(self.tmp, "inst", "state"),
                        AGENT_SYNC_EXTERNAL=os.path.join(self.tmp, "mail"), AGENT_SYNC_KEYDIR=os.path.join(self.tmp, "keys"))

    def hw(self, *a, ok=True):
        r = subprocess.run([sys.executable, "-m", "hivewright"] + list(a), env=self.env, capture_output=True, text=True, timeout=60)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_help_config_and_messaging(self):
        self.assertIn("sync", self.hw("--help").stdout)
        self.assertEqual(self.hw("config", "state_dir").stdout.strip(), self.env["AGENT_SYNC_HOME"])
        self.assertTrue(self.hw("path", "stop_guard").stdout.strip().endswith("hooks/stop_guard.sh"))
        self.hw("sync", "register", "--agent", "lead", "--tool", "claude")
        self.hw("sync", "register", "--agent", "worker", "--tool", "codex")
        self.hw("sync", "send", "--from", "lead", "--to", "worker", "--kind", "request", "--subject", "hi", "--body", "b")
        self.assertIn("hi", self.hw("sync", "inbox", "--agent", "worker").stdout)
        self.assertNotEqual(self.hw("nope", ok=False).returncode, 0)

    def test_preamble(self):
        out = self.hw("config", "preamble", "claude_task", "t1", "/x/out").stdout
        self.assertIn("task id t1", out); self.assertIn("/x/out", out); self.assertTrue(out.rstrip().endswith("TASK:"))

    def test_plugins_are_opt_in(self):
        self.assertNotIn("source-cache", self.hw("--help").stdout)           # core is generic
        self.assertIn("no plugins enabled", self.hw("plugins").stdout)
        self.env["HIVEWRIGHT_PLUGINS"] = "bioinformatics"
        self.assertIn("source-cache", self.hw("--help").stdout)
        self.assertIn("run_r", self.hw("plugins").stdout)
        self.assertTrue(self.hw("path", "source-cache").stdout.strip().endswith("plugins/bioinformatics/source_cache.py"))
        # recall rule from the plugin fires on accessions, and only when the plugin is enabled
        hook = lambda: subprocess.run([sys.executable, os.path.join(PKG, "recall_hook.py"), "wake", "check GSE12345 metadata"],
                                      env=self.env, capture_output=True, text=True, timeout=60).stdout
        self.assertIn("RULE source_cache", hook())
        self.env["HIVEWRIGHT_PLUGINS"] = ""
        self.assertNotIn("RULE source_cache", hook())
        # a user plugin dir with its own plugin.json
        d = os.path.join(self.tmp, "pl", "mine"); os.makedirs(d)
        json.dump({"commands": {"hello": {"script": "h.py", "help": "say hi"}}}, open(os.path.join(d, "plugin.json"), "w"))
        open(os.path.join(d, "h.py"), "w").write("print('hi from plugin')\n")
        cfg = os.path.join(self.tmp, "c.toml")
        open(cfg, "w").write('[plugins]\nenabled=["mine"]\ndirs=[%r]\n' % os.path.join(self.tmp, "pl"))
        self.env["HIVEWRIGHT_CONFIG"] = cfg
        if sys.version_info >= (3, 11):
            self.assertEqual(self.hw("hello").stdout.strip(), "hi from plugin")


class Shims(unittest.TestCase):
    def test_legacy_paths_run_package_code(self):
        tmp = tempfile.mkdtemp()
        legacy, out = os.path.join(tmp, "legacy"), os.path.join(tmp, "out")
        os.makedirs(legacy)
        for f in ("agent_sync.py", "recall_hook2.py", "stop_guard.sh", "ops.py"):
            open(os.path.join(legacy, f), "w").write("# old\n")
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "make_shims.py"), "--legacy", legacy, "--package", PKG,
                            "--out", out, "--relative", "--env", "HIVEWRIGHT_HOME={here}"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(os.listdir(out)), ["agent_sync.py", "ops.py", "recall_hook2.py", "stop_guard.sh"])
        for f in os.listdir(out):
            os.replace(os.path.join(out, f), os.path.join(legacy, f))          # atomic install, as in production
        env = dict(os.environ, HIVEWRIGHT_CONFIG=os.path.join(tmp, "none.toml"), AGENT_SYNC_KEYDIR=os.path.join(tmp, "k"))
        env.pop("HIVEWRIGHT_HOME", None); env.pop("AGENT_SYNC_HOME", None)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(legacy, "agent_sync.py")] + list(a), env=env,
                                        capture_output=True, text=True, timeout=60)
        self.assertEqual(run("register", "--agent", "a", "--tool", "claude").returncode, 0)
        self.assertTrue(os.path.exists(os.path.join(legacy, "state", "agents", "a.json")), "state stays in the legacy folder")
        # imported as a module (old scripts do `import agent_sync as A`)
        code = "import sys; sys.path.insert(0, %r); import agent_sync as A; print(A.HOME)" % legacy
        o = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True).stdout.strip()
        self.assertEqual(o, os.path.join(legacy, "state"))
        # shell hook shim: stdin passes through, exit 0 with an empty inbox
        r = subprocess.run(["bash", os.path.join(legacy, "stop_guard.sh")], input=json.dumps({"stop_hook_active": True}),
                           env=dict(env, AGENT_SYNC_HOME=os.path.join(legacy, "state")), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
