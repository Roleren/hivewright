#!/usr/bin/env python3
"""Tests for brief.py (run: python3 tests/test_brief.py)."""
import io, os, subprocess, sys, tempfile, unittest, contextlib

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
sys.path.insert(0, D)
import brief  # noqa: E402

GOOD = """STATUS: DONE
ANSWER: 12 of 14 studies pass.
  Two fail on offsets.
NUMBERS: {tsv}
FILES: {tsv} ; {d}
OPEN: -
NEXT: rerun the two
"""


def run(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = brief.main(list(args))
    return rc, buf.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.tsv = os.path.join(self.d, "n.tsv")
        open(self.tsv, "w").write("a\t1\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_writes_brief_and_short_prompt(self):
        out = os.path.join(self.d, "task1")
        rc, o = run("new", "t-1", "--goal", "Count things", "--out", out, "--inputs", "a.csv; b.csv", "--kind", "collect")
        self.assertEqual(rc, 0)
        b = open(os.path.join(out, "BRIEF.md")).read()
        self.assertIn("Count things", b)
        self.assertIn("- a.csv\n- b.csv", b)
        self.assertIn(f"{out}/RESULT.txt", b)
        self.assertNotRegex(b, r"\{[A-Z_]+\}")
        self.assertIn('MODEL: haiku', o)
        prompt = [l for l in o.splitlines() if l.startswith("PROMPT:")][0]
        self.assertLess(len(prompt), 400)
        self.assertIn(os.path.join(out, "BRIEF.md"), prompt)
        with self.assertRaises(SystemExit):       # no silent overwrite
            run("new", "t-1", "--goal", "x", "--out", out)
        rc, _ = run("new", "t-1", "--goal", "y", "--out", out, "--force")
        self.assertIn("y", open(os.path.join(out, "BRIEF.md")).read())

    def test_bad_task_id(self):
        with self.assertRaises(SystemExit):
            run("new", "../x", "--goal", "g", "--out", self.d)

    def test_check_good(self):
        open(os.path.join(self.d, "RESULT.txt"), "w").write(GOOD.format(tsv=self.tsv, d=self.d))
        rc, o = run("check", self.d)
        self.assertEqual(rc, 0, o)
        self.assertTrue(o.startswith("RESULT OK"))
        rc, o = run("line", self.d)
        self.assertIn("DONE: 12 of 14 studies pass. Two fail on offsets.", o)
        self.assertNotIn("contract", o)

    def test_check_problems(self):
        bad = GOOD.format(tsv="rel/path.tsv", d="/nonexistent_xyz").replace("STATUS: DONE", "STATUS: OK")
        bad = bad.replace("OPEN: -\n", "") + "\n".join(["  more"] * 10) + "\nrandom text\n"
        open(os.path.join(self.d, "RESULT.txt"), "w").write(bad)
        rc, o = run("check", self.d)
        self.assertEqual(rc, 1)
        for s in ["STATUS must be", "missing OPEN", "not an absolute path", "does not exist", "not a field", "lines (max 15)"]:
            self.assertIn(s, o)

    def test_order_and_answer_length(self):
        t = GOOD.format(tsv=self.tsv, d=self.d)
        t = t.replace("ANSWER: 12 of 14 studies pass.\n  Two fail on offsets.\n", "")
        t = t.replace("NEXT: rerun the two\n", "NEXT: x\nANSWER: a\n  b\n  c\n  d\n  e\n  f\n")
        _, probs = brief.parse(t)
        self.assertTrue(any("out of order" in p for p in probs), probs)
        self.assertTrue(any("ANSWER has 6 lines" in p for p in probs), probs)

    def test_no_result(self):
        rc, o = run("check", self.d)
        self.assertEqual(rc, 2)

    def test_cli(self):
        r = subprocess.run([sys.executable, os.path.join(D, "brief.py"), "check", self.d], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
