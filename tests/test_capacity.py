#!/usr/bin/env python3
"""Tests for capacity.py (urgency_enforcement_20261203). Fixture world in a temp dir; never touches live state.
Run: python3 tests/test_capacity.py"""
import glob
import atexit, json, os, shutil, subprocess, sys, tempfile, time, unittest, warnings
warnings.simplefilter("ignore", ResourceWarning)

D = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
CAP = os.path.join(D, "capacity.py")
NOW = 1796306400.0          # 2026-12-03T14:00:00Z
ISO = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))
TASK_HEAD = "id\tstatus\tpriority\towner\ttitle\tpath\tnext\ton_finish\tbudget_ktok\tcreated\tupdated\tref\n"
WAIT_HEAD = "id\tsince\titem\tstatus\tdone_at\ton\ttask\tnote\n"


class World:
    def __init__(self, coord_week=87, bc_week=0, codex=None, api_spent_today=0.0):
        self.t = tempfile.mkdtemp(prefix="captest_")
        atexit.register(shutil.rmtree, self.t, True)
        for sub in ("state", "mail", "inbox", "ops", "api"):
            os.makedirs(os.path.join(self.t, sub))
        dg = {"usage": {"coordinator": {"week": coord_week, "week_resets": ISO(NOW + 4.6 * 86400)},
                        "remote-claude": {"week": bc_week, "week_resets": ISO(NOW + 6 * 86400)}},
              "idle_detail": {"codex-owner": {"busy": False}}}
        json.dump(dg, open(self.p("digest.json"), "w"))
        self.codex = codex or {"status": "available", "weekly_used_pct": 50, "weekly_resets_utc": "2026-12-06 10:00"}
        open(self.p("ops/tasks.tsv"), "w").write(TASK_HEAD)
        open(self.p("ops/waiting.tsv"), "w").write(WAIT_HEAD)
        json.dump({"balance_usd": 252, "as_of": "2026-12-02", "ledger_at_as_of": 0}, open(self.p("api/credit.json"), "w"))
        led = open(self.p("api/ledger.tsv"), "w")
        if api_spent_today:
            led.write(f"2026-12-03T09:00:00Z\t{api_spent_today}\tsonnet\t/x\ts\tn\n")
        led.close()

    def p(self, x):
        return os.path.join(self.t, x)

    def task(self, tid, title, prio="P1", status="ready", owner="coordinator", age_h=1, nxt=""):
        c = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - age_h * 3600))
        open(self.p("ops/tasks.tsv"), "a").write(f"{tid}\t{status}\t{prio}\t{owner}\t{title}\t\t{nxt}\t\t\t{c}\t{c}\t\n")

    def wait(self, wid, age_h, on="Owner"):
        s = time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOW - age_h * 3600))
        open(self.p("ops/waiting.tsv"), "a").write(f"{wid}\t{s}\tquestion\topen\t\t{on}\t\t\n")

    def mail_to_bc(self, mid, subject, age_h, body=""):
        json.dump({"time": ISO(NOW - age_h * 3600), "subject": subject, "body": body},
                  open(self.p(f"mail/{mid}.json"), "w"))

    def reply_from_bc(self, mid, subject, age_h, body=""):
        json.dump({"time": ISO(NOW - age_h * 3600), "from": "signed:remote-claude", "subject": subject, "body": body},
                  open(self.p(f"inbox/{mid}.json"), "w"))

    def run(self, *args, stdin="", extra=None, now=NOW):
        env = dict(os.environ, CAP_NOW=str(now), CAP_STATE=self.p("state"), CAP_DIGEST=self.p("digest.json"),
                   CAP_MAIL=self.p("mail"), CAP_INBOX=self.p("inbox"), CAP_CODEX_JSON=json.dumps(self.codex),
                   OPS_STATE=self.p("ops"), CLAUDE_API_DIR=self.p("api"), API_TASKS_DIR=self.p("api_tasks"),
                   CAP_PROJECT_KEY="-path-to-project")
        env.pop("CAPACITY_GUARD", None)
        env.update(extra or {})
        r = subprocess.run([sys.executable, CAP] + list(args), input=stdin, capture_output=True, text=True, env=env, timeout=30)
        return r.returncode, r.stdout

    def json(self, **kw):
        return json.loads(self.run("json", **kw)[1])


class T(unittest.TestCase):
    def test_remote_claude_idle_alarm_and_stop_block(self):
        w = World()
        w.task("t1", "verify 17 low-mRNA libraries (read-only check)")
        w.mail_to_bc("m1", "T100 sweep", 30)
        w.reply_from_bc("r1", "T100 done", 20)
        r = w.json()
        bc = [i for i in r["idle"] if i["worker"] == "remote-claude"]
        self.assertTrue(bc and bc[0]["level"] == 3, r)
        self.assertIn("t1(P1)", bc[0]["rows"])
        rc, out = w.run("stop", stdin="{}")
        self.assertEqual(rc, 2); self.assertIn("remote-claude", out); self.assertIn("snooze", out)
        # rate limit: a second stop within 45 min passes
        rc, out = w.run("stop", stdin="{}", now=NOW + 600)
        self.assertEqual((rc, out), (0, ""))
        # after 45 min it blocks again, then backs off (90 min) for the same idle episode
        rc, _ = w.run("stop", stdin="{}", now=NOW + 46 * 60)
        self.assertEqual(rc, 2)
        self.assertEqual(w.run("stop", stdin="{}", now=NOW + 46 * 60 + 60 * 60)[0], 0)
        self.assertEqual(w.run("stop", stdin="{}", now=NOW + 46 * 60 + 91 * 60)[0], 2)

    def test_stop_hook_active_never_blocks(self):
        w = World(); w.task("t1", "verify things"); w.reply_from_bc("r1", "idle, no task", 10)
        self.assertEqual(w.run("stop", stdin='{"stop_hook_active": true}'), (0, ""))

    def test_other_project_never_blocked(self):
        w = World(); w.task("t1", "verify things"); w.reply_from_bc("r1", "idle", 10)
        self.assertEqual(w.run("stop", stdin='{"transcript_path": "~/.claude/projects/-tmp-other/x.jsonl"}'), (0, ""))
        rc, _ = w.run("stop", stdin='{"transcript_path": "~/.claude/projects/-path-to-project/x.jsonl"}')
        self.assertEqual(rc, 2)

    def test_snooze_and_disable(self):
        w = World(); w.task("t1", "verify things"); w.reply_from_bc("r1", "idle", 10)
        rc, out = w.run("snooze", "2")
        self.assertEqual(rc, 2); self.assertIn("needs a reason", out)    # no reason -> refused
        rc, out = w.run("snooze", "2", "waiting for the owner's answer on scope")
        self.assertEqual(rc, 0)
        self.assertEqual(w.run("stop", stdin="{}"), (0, ""))
        self.assertIn("SNOOZE", open(w.p("state/capacity_events.tsv")).read())
        self.assertEqual(w.run("stop", stdin="{}", now=NOW + 3 * 3600)[0], 2)   # snooze expired
        w2 = World(); w2.task("t1", "verify things"); w2.reply_from_bc("r1", "idle", 10)
        self.assertEqual(w2.run("stop", stdin="{}", extra={"CAPACITY_GUARD": "off"}), (0, ""))
        open(w2.p("state/capacity_stop.off"), "w").close()
        self.assertEqual(w2.run("stop", stdin="{}"), (0, ""))
        self.assertTrue(w2.run("line")[1].startswith("CAPACITY"))           # stop.off keeps the visible line

    def test_remote_claude_open_task_is_busy(self):
        w = World(); w.task("t1", "verify things")
        w.mail_to_bc("m1", "T138 RNA low-mRNA libraries", 0.2)
        r = w.json()
        self.assertFalse([i for i in r["idle"] if i["worker"] == "remote-claude"])
        self.assertIn("open task", r["workers"]["remote-claude"])
        w.mail_to_bc("m0", "Daily status request", 0.1)           # routine mail never counts as a task
        self.assertIn("open task sent 12m", w.json()["workers"]["remote-claude"])

    def test_remote_claude_per_task_ids(self):
        # real case: T140/T141/T142 mailed, T139 done reply, acked, only T141 done -> still busy
        w = World(); w.task("t1", "verify things")
        w.mail_to_bc("m1", "T138 accepted; next: T140 a, T141 b, T142 c", 0.7)
        w.reply_from_bc("r0", "T138 done: x", 0.8)
        w.reply_from_bc("r1", "T139 done", 0.69)
        w.reply_from_bc("r2", "T140/T141/T142 acked: 3 sub-agents started", 0.15)
        w.reply_from_bc("r3", "T141 done", 0.05)
        self.assertIn("open task", w.json()["workers"]["remote-claude"])
        self.assertIn("T140", w.json()["workers"]["remote-claude"])
        w.reply_from_bc("r4", "T140 done", 0.04); w.reply_from_bc("r5", "T142 done", 0.03)
        self.assertNotIn("open task", w.json()["workers"]["remote-claude"])

    def test_remote_claude_open_id_expires_48h(self):
        w = World(); w.task("t1", "verify things")
        w.mail_to_bc("m1", "T150 something", 50)
        self.assertNotIn("open task", w.json()["workers"]["remote-claude"])

    def test_remote_claude_over_80_not_free(self):
        w = World(bc_week=85); w.task("t1", "verify things")
        self.assertIn("80%", w.json()["workers"]["remote-claude"])

    def test_coordinator_rows_never_dispatched(self):
        w = World(); w.task("t1", "Review RNA master filter design with Owner"); w.task("t2", "shared-library install of the analysis package")
        w.reply_from_bc("r1", "idle", 10)
        r = w.json()
        self.assertEqual(r["idle"], [])

    def test_codex_rules(self):
        w = World(codex={"status": "available", "weekly_used_pct": 92, "weekly_resets_utc": "2026-12-06 10:00"})
        w.task("t1", "fix bug in filterTranscripts")
        self.assertFalse([i for i in w.json()["idle"] if i["worker"] == "codex"])
        w.codex = {"status": "available", "weekly_used_pct": 92, "weekly_resets_utc": "2026-12-01 10:00"}
        r = w.json()
        self.assertTrue([i for i in r["idle"] if i["worker"] == "codex"]); self.assertIn("probe", r["workers"]["codex"])
        w.codex = {"status": "exhausted", "five_hour_resets_utc": "2026-12-03 18:00"}
        self.assertFalse([i for i in w.json()["idle"] if i["worker"] == "codex"])

    def test_api_only_when_over_pace(self):
        w = World(coord_week=30); w.task("t1", "fix bug in the parser")
        w.codex = {"status": "exhausted"}
        self.assertFalse([i for i in w.json()["idle"] if i["worker"] == "api"])
        w2 = World(coord_week=87, api_spent_today=12.0); w2.task("t1", "fix bug in the parser"); w2.codex = {"status": "exhausted"}
        self.assertFalse([i for i in w2.json()["idle"] if i["worker"] == "api"])     # only 13 USD left (< 15)
        w3 = World(coord_week=87); w3.task("t1", "fix bug in the parser"); w3.codex = {"status": "exhausted"}
        api = [i for i in w3.json()["idle"] if i["worker"] == "api"]
        self.assertTrue(api and api[0]["level"] == 3)                                   # idle since 06:00 UTC = 8 h
        os.makedirs(w3.p("api_tasks/run1"), exist_ok=True)                              # an api_task in flight = busy
        open(w3.p("api_tasks/run1/progress.log"), "w").write("START\n"); os.utime(w3.p("api_tasks/run1/progress.log"), (NOW, NOW))
        for f in glob.glob(w3.p("state/capacity_cache*")): os.remove(f)
        self.assertFalse([i for i in w3.json()["idle"] if i["worker"] == "api"])

    def test_aging_and_unsent(self):
        w = World(bc_week=95)
        w.task("t1", "Human master rebuild with Owner", age_h=30)
        w.task("t2", "verify X", owner="remote-claude", age_h=2)
        w.wait("w1", 50); w.wait("w2", 50, on="a peer")
        r = w.json()
        self.assertEqual([a[0] for a in r["aging_ready"]], ["t1"])
        self.assertEqual([a[0] for a in r["aging_wait"]], ["w1"])
        self.assertEqual(r["unsent"], ["t2"])
        self.assertEqual(r["level"], 2)
        self.assertEqual(w.run("stop", stdin="{}"), (0, ""))         # aging alone never blocks
        w.mail_to_bc("m1", "T5 please do t2", 1)
        self.assertEqual(w.json()["unsent"], [])

    def test_quiet_when_nothing(self):
        w = World(bc_week=95, coord_week=30)
        w.codex = {"status": "exhausted"}
        self.assertEqual(w.run("line"), (0, ""))
        self.assertEqual(w.run("stop", stdin="{}"), (0, ""))

    def test_fail_open(self):
        w = World()
        open(w.p("digest.json"), "w").write("{broken")
        open(w.p("ops/tasks.tsv"), "w").write("garbage\n\x00\n")
        for mode in ("line", "brief", "stop"):
            rc, _ = w.run(mode, stdin="not json")
            self.assertIn(rc, (0, 2))
        rc, out = w.run("line", extra={"CAP_STATE": "/nonexistent/dir/x"})
        self.assertEqual(rc, 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
