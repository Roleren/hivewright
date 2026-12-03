#!/usr/bin/env python3
"""Tests for the DOC block of tick.py (stub auto_publish via TICK_DOC_SCRIPT; always --no-mark, so no state writes)."""
import os, subprocess, sys, tempfile, unittest

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
TICK = os.path.join(D, "tick.py")
STUB = """import sys
mode = sys.argv[1]
if mode == "crash": raise SystemExit(3)
print(f"DOC stub mode={sys.argv[-1]}")
print("  line2"); print("line3"); print("line4 never shown")
"""


class T(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.stub = os.path.join(self.td.name, "stub.py")
        open(self.stub, "w").write(STUB)
        self.mark = os.path.join(D, "state", "tick_last.json")
        self.mark_m = os.path.getmtime(self.mark) if os.path.exists(self.mark) else None

    def tearDown(self):
        self.td.cleanup()
        now = os.path.getmtime(self.mark) if os.path.exists(self.mark) else None
        self.assertEqual(now, self.mark_m, "tick marker must not change in --no-mark tests")

    def tick(self, *args, env=None):
        e = {**os.environ, "TICK_DOC_SCRIPT": self.stub, **(env or {})}
        return subprocess.run([sys.executable, TICK, "--no-mark", "--max-bytes", "20000", *args],
                              capture_output=True, text=True, env=e, timeout=120).stdout

    def test_status_mode_without_mark(self):
        o = self.tick()
        self.assertIn("DOC stub mode=status", o)
        self.assertIn("  line2", o)
        self.assertNotIn("line4", o)
        self.assertLess(o.index("DOC stub"), o.index("BOARD"))

    def test_disabled(self):
        self.assertNotIn("DOC", self.tick("--no-doc"))
        self.assertNotIn("DOC", self.tick(env={"TICK_DOC": "0"}))

    def test_broken_script_never_breaks_tick(self):
        o = self.tick(env={"TICK_DOC_SCRIPT": os.path.join(self.td.name, "missing.py")})
        self.assertIn("DOC (no output)", o)
        self.assertIn("BOARD", o)

    def test_real_status_is_one_line(self):
        e = dict(os.environ); e.pop("TICK_DOC_SCRIPT", None)
        o = subprocess.run([sys.executable, TICK, "--no-mark", "--max-bytes", "20000"], capture_output=True, text=True,
                           env=e, timeout=120).stdout
        doc = [l for l in o.splitlines() if l.startswith("DOC")]
        self.assertEqual(len(doc), 1, o)


if __name__ == "__main__":
    unittest.main(verbosity=1)
