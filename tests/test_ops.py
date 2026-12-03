#!/usr/bin/env python3
"""Tests for ops.py (run: python3 tests/test_ops.py). Uses a temporary OPS_STATE; never touches ops_state/."""
import contextlib, io, os, subprocess, sys, tempfile, threading, unittest

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
sys.path.insert(0, D)
import ops  # noqa: E402

BOARD = """# board
## RUNNING
- job-a: wave 5 continue
- some free text running item
## WAITING ON OWNER
- Fig 4E OK?
- Parked: t109 classifier
## READY / TODO (priority order)
1. First ready thing
2. Second ready thing
3. Third ready thing
## DONE today
- old
"""


def run(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ops.main(list(args))
    return buf.getvalue()


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OPS_STATE"] = self.tmp.name

    def tearDown(self):
        os.environ.pop("OPS_STATE", None)
        self.tmp.cleanup()

    def test_lifecycle(self):
        run("task", "add", "t1", "--title", "Do\tthing\nnow", "--priority", "P1", "--on-finish", "tell owner")
        run("task", "add", "t2", "--title", "Other", "--priority", "P0")
        run("task", "add", "t3", "--title", "Low", "--priority", "P3")
        self.assertEqual(run("next").splitlines()[0][:2], "t2")
        run("task", "start", "t3")
        self.assertTrue(run("next").startswith("t3 [running"))
        o = run("task", "done", "t1", "--note", "result in X")
        self.assertIn("on finish: tell owner", o)
        t = {x.id: x for x in ops.load("tasks")}
        self.assertEqual(t["t1"].status, "done")
        self.assertEqual(t["t1"].title, "Do thing now")        # tabs/newlines cleaned
        self.assertEqual(t["t1"].next, "result in X")
        run("task", "wait", "t2", "--on", "Owner OK")
        run("task", "set", "t3", "priority=P1", "path=/x/y")
        t = {x.id: x for x in ops.load("tasks")}
        self.assertEqual((t["t2"].status, t["t2"].next), ("waiting", "Owner OK"))
        self.assertEqual((t["t3"].priority, t["t3"].path), ("P1", "/x/y"))
        self.assertNotIn("t1", run("list"))
        self.assertIn("t1", run("list", "--all"))
        ev = [e.event for e in ops.load("events")]
        self.assertEqual(ev, ["add", "add", "add", "start", "done", "wait", "set"])

    def test_errors(self):
        run("task", "add", "t1", "--title", "x")
        for args in (["task", "add", "t1", "--title", "dup"], ["task", "add", "bad id", "--title", "x"],
                     ["task", "set", "t1", "status=nope"], ["task", "set", "t1", "created=x"], ["task", "done", "zz"],
                     ["task", "add", "t9", "--title", "x", "--priority", "P7"]):
            with self.assertRaises(SystemExit, msg=args):
                run(*args)

    def test_wait_decide_render(self):
        run("wait", "add", "Fig", "4E", "OK?")
        run("wait", "add", "APPRIS order")
        run("wait", "done", "w1")
        self.assertEqual(run("wait", "list").split()[0], "w2")
        run("decide", "daily /clear OK", "--ref", "/p")
        for i in range(30):
            run("task", "add", f"r{i}", "--title", f"ready {i}")
        run("task", "start", "r0"); run("task", "done", "r1")
        out = os.path.join(self.tmp.name, "B.md")
        run("render", "--short", "--out", out)
        b = open(out).read()
        self.assertLessEqual(len(b.splitlines()), 40)
        self.assertIn("## RUNNING (1)", b)
        self.assertIn("## READY (priority order) (28)", b)
        self.assertIn("+18 more", b)
        self.assertIn("w2 APPRIS order", b)
        self.assertNotIn("w1 Fig", b)
        self.assertIn("daily /clear OK", b)
        self.assertIn("r1 ", b.split("## DONE 24h")[1])

    def test_import_idempotent(self):
        bp = os.path.join(self.tmp.name, "hand_board.md")
        open(bp, "w").write(BOARD)
        o = run("import-board", "--board", bp, "--dry-run")
        self.assertIn("5 tasks, 1 waiting", o)
        self.assertEqual(ops.load("tasks"), [])
        run("import-board", "--board", bp)
        ts = {t.id: t for t in ops.load("tasks")}
        self.assertIn("job-a", ts)
        self.assertEqual(ts["job-a"].status, "running")
        self.assertEqual(sorted(t.priority for t in ts.values() if t.status == "ready"), ["P1", "P1", "P2"])
        self.assertEqual(len(ops.load("waiting")), 1)
        self.assertIn("0 tasks, 0 waiting", run("import-board", "--board", bp))

    def test_concurrent_adds(self):
        def add(i):
            subprocess.run([sys.executable, os.path.join(D, "ops.py"), "task", "add", f"c{i}", "--title", f"c {i}"],
                           env=dict(os.environ), check=True, capture_output=True)
        th = [threading.Thread(target=add, args=(i,)) for i in range(12)]
        [x.start() for x in th]; [x.join() for x in th]
        self.assertEqual(len(ops.load("tasks")), 12)
        self.assertEqual(len(ops.load("events")), 12)


if __name__ == "__main__":
    unittest.main(verbosity=1)
