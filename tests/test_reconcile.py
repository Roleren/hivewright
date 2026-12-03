#!/usr/bin/env python3
"""Tests for reconcile.py with a temporary OPS_STATE, job store and sub-agent folder (python3 tests/test_reconcile.py)."""
import json, os, sys, tempfile, unittest

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
TMP = tempfile.mkdtemp()
os.environ["OPS_STATE"] = os.path.join(TMP, "ops"); os.environ["OPS_NO_RENDER"] = "1"
sys.path.insert(0, D)
import ops, reconcile  # noqa: E402

reconcile.JOBS = os.path.join(TMP, "jobs"); reconcile.PROJECTS = os.path.join(TMP, "projects")
SUB = os.path.join(reconcile.PROJECTS, "p", "s", "subagents")
os.makedirs(reconcile.JOBS); os.makedirs(SUB)


def job(i, status, **kw):
    json.dump(dict(id=i, status=status, owner="coordinator", started=ops.now(), ended=ops.now(), **kw),
              open(os.path.join(reconcile.JOBS, i + ".json"), "w"))


def agent(i, desc, finished):
    json.dump({"description": desc, "spawnDepth": 1, **({"finished": True} if finished else {})},
              open(os.path.join(SUB, f"agent-{i}.meta.json"), "w"))
    open(os.path.join(SUB, f"agent-{i}.jsonl"), "w").write(json.dumps({"message": {"content": "prompt text"}}) + "\n")


def row(i):
    return next(t for t in ops.load("tasks") if t.id == i)


class T(unittest.TestCase):
    def test_all(self):
        tasks = []
        mk = lambda i, title, owner="coordinator", ref="", next_="": ops.add_task(
            tasks, i, title, owner=owner, status="running", ref=ref, next_=next_)
        mk("r-jobdone", "explicit job link", ref="job:j-done")
        mk("j-same", "row id equals job id")
        mk("r-live", "live job", ref="job:j-live")
        mk("r-fail", "failed job", ref="job:j-fail")
        mk("r-agent", "explicit agent", owner="subagent", ref="agent:aaa111")
        mk("r-guess", "peak atlas version one build", owner="subagent")
        mk("r-inferred", "work that names job j-done in text")
        mk("r-none", "nothing linked")
        ops.save("tasks", tasks)
        job("j-done", "done"); job("j-same", "done"); job("j-live", "running"); job("j-fail", "failed")
        job("j-orphan", "running")
        agent("aaa111", "some description", True); agent("bbb222", "peak atlas build", True)
        dry = reconcile.run(apply=False)
        self.assertEqual(row("r-jobdone").status, "running")              # report only
        self.assertEqual(len(dry["closed"]), 3)
        res = reconcile.run(apply=True)
        for i in ("r-jobdone", "j-same", "r-agent"):
            self.assertEqual(row(i).status, "done", i)
            self.assertIn("auto-closed", row(i).next)
        for i in ("r-live", "r-fail", "r-guess", "r-inferred", "r-none"):
            self.assertEqual(row(i).status, "running", i)                 # never closed on a guess / failure
        self.assertEqual(row("r-guess").ref, "agent?:bbb222")
        fl = " | ".join(res["flags"])
        self.assertIn("FAILED r-fail", fl); self.assertIn("ENDED r-inferred", fl)
        self.assertIn("j-orphan", res["norow"]); self.assertNotIn("j-live", res["norow"])
        res2 = reconcile.run(apply=True)                                  # idempotent; the guess is now flagged
        self.assertEqual(res2["closed"], [])
        self.assertIn("HANDBACK r-guess", " | ".join(res2["flags"]))
        self.assertTrue(any(k == "done" for k, _ in reconcile.agents_report()))


if __name__ == "__main__":
    unittest.main()
