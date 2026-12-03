"""hivemind (hm_build / hm / hm_index / recall) on a throwaway tree. stdlib only; touches no real state.

Run: python3 -m pytest tests/test_hivemind.py -q   or   python3 -m unittest tests.test_hivemind
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
DATA_NAMES = {"catalog.sqlite", "catalog.tsv", "notes.tsv", "synonyms.tsv", "tags.tsv", "chat.tsv", "chat_offsets.json",
              "indices", ".build.lock"}


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def write(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)


class HivemindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        while True:   # the built-in secret exclusions (token/secret/key/...) must not match the temp root itself
            cls.tmp = tempfile.mkdtemp(prefix="hwtest_")
            if not re.search(r"token|secret|key|credential|oauth|passw|gargle", cls.tmp, re.I):
                break
            shutil.rmtree(cls.tmp)
        t = cls.tmp
        cls.home = os.path.join(t, "hmhome")
        src = os.path.join(t, "work")
        write(f"{src}/flux_task/README.md", "# Flux capacitor calibration report\n\nCalibrated the flux capacitor at 88 mph.\n")
        write(f"{src}/flux_task/run_calibration.py", "#!/usr/bin/env python3\n# calibrate the flux capacitor and write plot.png\nprint(1)\n")
        write(f"{src}/flux_task/secret_token.txt", "flux capacitor credentials\n")
        write(f"{src}/flux_task/private_plan.md", "# flux capacitor private plan\n")
        write(f"{src}/crashes/postmortem.md", "# Worker postmortem\n\nThe nightly worker died with a traceback in the parser.\n")
        write(f"{src}/embargo/notes.md", "# flux capacitor results under hushword embargo\n")
        cls.peer = os.path.join(t, "peerwork")
        write(f"{cls.peer}/gadget/README.md", "# Gyroscopic wombat stabiliser\n\nNotes about the wombat stabiliser.\n")
        mem = os.path.join(t, "memory")
        write(f"{mem}/kettle-rule.md", "---\ndescription: always descale the kettle before brewing\n---\n")
        tr = os.path.join(t, "transcripts")
        line = {"type": "user", "kind": "human", "timestamp": "2026-11-30T10:00:00Z",
                "message": {"content": "please investigate the marmalade dispatcher latency"}}
        write(f"{tr}/abcdef12-session.jsonl", json.dumps(line, separators=(",", ":")) + "\n")
        write(f"{t}/boards/team.md", "# Board\n- 2026-11-29 migrate the pelican scheduler to the new queue backend\n")
        write(f"{t}/AGENTS.md", "Rule: never recalibrate the flux capacitor without a backup.\n")
        cls.cfg = os.path.join(t, "hivewright.toml")
        write(cls.cfg, f'''[paths]
workspace = "{t}"
instance_dir = "{t}/instance"
hivemind_dir = "{cls.home}"
memory_dir = "{mem}"

[agents]
coordinator = "boss"

[hivemind]
sources = [{{ path = "{src}", depth = 3, agent = "tester" }}]
board_files = ["boards/*.md"]
transcripts_dir = "{tr}"
exclude_regex = 'private_plan|\\.ssh'
exclude_text_regex = 'hushword'

[recall]
rule_globs = ["AGENTS.md"]
code_roots = []
packages = []
''')
        cls.env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("HM_", "HIVEWRIGHT", "HW_", "AGENT_SYNC", "CAP_", "CLEAR_"))}
        cls.env.update(HM_HOME=cls.home, HIVEWRIGHT_CONFIG=cls.cfg, HIVEWRIGHT_HOME=os.path.join(t, "instance"))
        cls.code_before = set(os.listdir(SRC))
        cls.build()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def run_py(cls, script, *args, agent=None, check=True):
        env = dict(cls.env)
        if agent:
            env["HM_AGENT"] = agent
        r = subprocess.run([sys.executable, os.path.join(SRC, script), *args], cwd=cls.tmp, env=env,
                           capture_output=True, text=True, timeout=120)
        if check and r.returncode != 0:
            raise AssertionError(f"{script} {args} failed ({r.returncode}): {r.stdout}\n{r.stderr}")
        return r

    @classmethod
    def build(cls):
        return cls.run_py("hm_build.py")

    def hm(self, *args, **kw):
        return self.run_py("hm.py", *args, **kw).stdout

    def test_build_and_query(self):
        self.assertTrue(os.path.exists(os.path.join(self.home, "catalog.sqlite")))
        self.assertTrue(os.path.exists(os.path.join(self.home, "catalog.tsv")))
        out = self.hm("flux capacitor calibration")
        self.assertIn("flux_task", out)
        self.assertIn("run_calibration.py", out)
        self.assertRegex(out, r"task\s+tester")
        self.assertIn("# catalog built", out)

    def test_exclusions(self):
        cat = read(os.path.join(self.home, "catalog.tsv"))
        self.assertNotIn("secret_token.txt", cat)       # built-in secret exclusion
        self.assertNotIn("private_plan", cat)           # [hivemind].exclude_regex
        self.assertNotIn("hushword", cat)               # [hivemind].exclude_text_regex
        self.assertNotIn("secret_token", self.hm("flux capacitor credentials", "-n", "30"))

    def test_other_sources(self):
        self.assertIn("kettle-rule.md", self.hm("descale kettle", "-k", "memory"))
        self.assertIn("marmalade", self.hm("marmalade dispatcher", "-k", "ask"))
        self.assertIn("team.md", self.hm("pelican scheduler", "-k", "board"))

    def test_example_synonyms(self):
        # "segfault" is in the shipped example concept "crash", like "traceback" in postmortem.md
        self.assertIn("postmortem.md", self.hm("segfault"))
        self.assertIn("crash:", self.hm("syn", "segfault"))

    def test_note(self):
        out = self.hm("note", "zebra xylophone pointer", "/opt/xylophone/README.md")
        self.assertIn("noted", out)
        self.assertIn("xylophone", read(os.path.join(self.home, "notes.tsv")))
        self.build()
        self.assertIn("/opt/xylophone/README.md", self.hm("zebra xylophone"))
        r = self.run_py("hm.py", "note", "x", os.path.join(self.tmp, "secret_token.txt"), check=False)
        self.assertNotEqual(r.returncode, 0)

    def test_syn_add(self):
        out = self.hm("syn", "gizmo", "doohickey, thingamajig")
        self.assertIn("concept gizmo updated", out)
        p = os.path.join(self.home, "synonyms.tsv")
        txt = read(p)
        self.assertIn("gizmo\tdoohickey, thingamajig", txt)
        self.assertIn("crash\t", txt)                   # seeded from the shipped example
        self.assertIn("gizmo:", self.hm("syn", "thingamajig"))

    def test_personal_index(self):
        out = self.run_py("hm_index.py", "add", "alice", self.peer, agent="alice").stdout
        self.assertIn("added to indices/alice/sources.tsv", out)
        r = self.run_py("hm.py", "index", "add", "alice", self.peer, agent="bob", check=False)
        self.assertNotEqual(r.returncode, 0)            # peers write only their own index
        self.run_py("hm.py", "index", "build", "alice", agent="alice")
        self.assertTrue(os.path.exists(os.path.join(self.home, "indices", "alice", "catalog.sqlite")))
        out = self.hm("wombat stabiliser", agent="alice")
        self.assertIn("[alice]", out)
        self.assertIn("gadget", out)
        self.assertNotIn("gadget", self.hm("wombat stabiliser"))   # master catalog untouched
        self.assertIn("gadget", self.hm("--index", "alice", "wombat"))
        self.hm("note", "--mine", "ocelot reminder", self.peer, agent="alice")
        self.assertIn("ocelot", read(os.path.join(self.home, "indices", "alice", "notes.tsv")))
        self.assertIn("alice:", self.run_py("hm.py", "index", "list").stdout)

    def test_recall(self):
        out = self.run_py("recall.py", "-n", "4", "--no-code", "flux", "capacitor", "calibration").stdout
        self.assertIn("RULES", out)
        self.assertIn("AGENTS.md", out)
        self.assertIn("DONE BEFORE", out)
        self.assertIn("flux_task", out)

    def test_zz_no_data_next_to_code(self):
        new = set(os.listdir(SRC)) - self.code_before
        self.assertFalse(new & DATA_NAMES, f"data files written next to the code: {new & DATA_NAMES}")
        self.assertFalse(os.path.exists(os.path.join(SRC, "catalog.sqlite")))


if __name__ == "__main__":
    unittest.main()
