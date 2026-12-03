#!/usr/bin/env python3
"""Tests for progress_watch.py (coordinator 2026-11-30). Temporary AGENT_SYNC_HOME, real processes, windows of seconds.
Cases: hung job (blocked on a FIFO, 0 CPU), silently dead pid watch, slow-but-alive job (CPU, quiet log), overdue notice,
Discord only on the repeat and never while the terminal is active, recovery message, pipeline stage heartbeat (exact
rule), and a replay of the 2026-11-30 retrim-local-w05g log (pipe_counts hang at ~09:52 while the log kept growing).
Run: python3 tests/test_progress_watch.py"""
import datetime as dt, glob, json, os, re, shutil, signal, subprocess, sys, tempfile, time, unittest

SRC = os.environ.get("AGENT_SYNC_SRC") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
W05G_LOG = os.path.join(SRC, "state", "jobs", "retrim-local-w05g.log")
W05G_SESSION = "/data/pipeline/session_logs/2026-11-30 06:39:28.7898049354553"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="pw_test_")
        self.home = os.path.join(self.tmp, "state"); os.makedirs(os.path.join(self.home, "jobs"))
        self.term = os.path.join(self.tmp, "term.ts")
        self.dlog = os.path.join(self.tmp, "discord.txt")
        stub = os.path.join(self.tmp, "discord_stub.sh")
        open(stub, "w").write("#!/bin/bash\necho \"$1\" >> %s\n" % self.dlog); os.chmod(stub, 0o755)
        self.env = dict(os.environ, AGENT_SYNC_HOME=self.home, AGENT_SYNC_EXTERNAL=os.path.join(self.tmp, "ext"),
                        PW_TERMINAL_TS=self.term, PW_DISCORD_CMD=stub, PW_REPEAT_MIN_S="0",
                        PW_TRANSCRIPT_DIRS=os.path.join(self.tmp, "transcripts"))
        os.makedirs(os.path.join(self.tmp, "transcripts"))
        self.env.pop("PW_NO_DISCORD", None)
        self.procs = []
        A_write = {"time": dt.datetime.now(dt.timezone.utc).isoformat()}
        json.dump(A_write, open(os.path.join(self.home, "jobs", "runner.health.json"), "w"))

    def tearDown(self):
        # kill each fixture's whole process group (started with start_new_session=True): killing only the parent left
        # forked subshells such as `( read x < fifo3 ) &` running forever with the parent bash's command line
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                p.wait(5)
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pw(self, *args):
        r = subprocess.run([sys.executable, os.path.join(SRC, "progress_watch.py")] + list(args), env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def start(self, argv, log):
        f = open(log, "a")
        p = subprocess.Popen(argv, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        self.procs.append(p)
        return p

    def fake_job(self, jid, p, log, **kw):
        start = open("/proc/%d/stat" % p.pid).read().rsplit(")", 1)[1].split()[19]
        j = dict(id=jid, owner="tester", argv=["x"], cwd=self.tmp, status="running", attempts=1, log=log, pid=p.pid,
                 pid_start=start, started=dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(), **kw)
        json.dump(j, open(os.path.join(self.home, "jobs", jid + ".json"), "w"))
        return j

    def inbox(self, who="tester"):
        out = []
        for f in sorted(glob.glob(os.path.join(self.home, "inbox", who, "new", "*.json"))):
            out.append(json.load(open(f)))
        return out

    def rounds(self, n, gap=1.1):
        for _ in range(n):
            self.pw("once"); time.sleep(gap)


class Cases(Base):
    def test_hung_job_alerts_once_then_repeats_with_discord(self):
        fifo = os.path.join(self.tmp, "fifo"); os.mkfifo(fifo)
        log = os.path.join(self.tmp, "hung.log")
        p = self.start(["bash", "-c", "echo a; echo b; echo c; read x < %s" % fifo], log)
        time.sleep(0.5)
        self.fake_job("hung-1", p, log)
        self.pw("add", "--job", "hung-1", "--owner", "tester", "--heartbeat", "3s", "--discord")
        self.rounds(5)                   # t=0..4.4: window 3 s, two missing samples needed
        msgs = [m for m in self.inbox() if m["kind"] == "alert"]
        self.assertEqual(len(msgs), 1, [m["subject"] for m in self.inbox()])
        m = msgs[0]
        self.assertTrue(m["subject"].startswith("WATCH hung-1 STALLED"), m["subject"])
        self.assertTrue(m["needs_ack"])
        self.assertIn("last log line: c", m["body"])
        self.assertRegex(m["body"], r"blocked: (open|read|wchan)")      # bash blocks opening/reading the FIFO
        self.assertFalse(os.path.exists(self.dlog))                     # Discord only on the repeat
        self.rounds(4)
        msgs = [m for m in self.inbox() if m["kind"] == "alert"]
        self.assertEqual(len(msgs), 2)
        self.assertIn("STILL STALLED", msgs[1]["subject"])
        self.assertTrue(os.path.exists(self.dlog))
        self.rounds(4)
        self.assertEqual(len([m for m in self.inbox() if m["kind"] == "alert"]), 2)   # then silence
        self.assertIsNone(p.poll())                                                 # never kills
        # recovery: the job writes again
        with open(fifo, "w") as f:
            f.write("go\n")
        p.wait(5)
        open(log, "a").write("more\n")

    def test_no_discord_while_terminal_active(self):
        open(self.term, "w").write("x")
        fifo = os.path.join(self.tmp, "fifo2"); os.mkfifo(fifo)
        log = os.path.join(self.tmp, "hung2.log")
        p = self.start(["bash", "-c", "echo a; read x < %s" % fifo], log)
        time.sleep(0.3)
        self.fake_job("hung-2", p, log)
        self.pw("add", "--job", "hung-2", "--owner", "tester", "--heartbeat", "3s", "--discord")
        self.rounds(9)
        self.assertEqual(len([m for m in self.inbox() if m["kind"] == "alert"]), 2)
        self.assertFalse(os.path.exists(self.dlog))

    def test_terminal_activity_from_transcript(self):
        tr = os.path.join(self.tmp, "transcripts", "s1.jsonl")
        now = dt.datetime.now(dt.timezone.utc)
        def entry(text, meta=None, ago=60):
            d = {"type": "user", "timestamp": (now - dt.timedelta(seconds=ago)).isoformat().replace("+00:00", "Z"),
                 "message": {"role": "user", "content": text}}
            if meta:
                d["isMeta"] = True
            return json.dumps(d) + "\n"
        code = ("import sys,time; sys.path.insert(0,%r); import progress_watch as P; "
                "print(P.terminal_active(time.time()))" % SRC)
        run = lambda: subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True).stdout.strip()
        open(tr, "w").write(entry("Another Claude session sent a message", ago=30) + entry("tick", meta=True, ago=10)
                            + entry("<task-notification>x</task-notification>", ago=5))
        self.assertEqual(run(), "False")
        open(tr, "a").write(entry("only when flagged discord", ago=1200) + entry("tick", meta=True, ago=1))
        self.assertEqual(run(), "False")          # typed 20 min ago: not active
        open(tr, "a").write(entry("please check w05h", ago=120))
        self.assertEqual(run(), "True")

    def test_recovery_message(self):
        log = os.path.join(self.tmp, "rec.log")
        p = self.start(["bash", "-c", "echo a; sleep 6; while true; do echo tick; sleep 0.3; done"], log)
        time.sleep(0.3)
        self.fake_job("rec-1", p, log)
        self.pw("add", "--job", "rec-1", "--owner", "tester", "--heartbeat", "2s")
        self.rounds(9, gap=1.0)
        subj = [m["subject"] for m in self.inbox()]
        self.assertTrue(any("STALLED" in s for s in subj), subj)
        self.assertTrue(any("progressing again" in s for s in subj), subj)

    def test_silently_dead_pid_watch(self):
        p = self.start(["bash", "-c", "sleep 1.5; exit 0"], os.path.join(self.tmp, "dead.log"))
        self.pw("add", "--pid", str(p.pid), "--owner", "tester", "--file", os.path.join(self.tmp, "never.txt") + "@1h")
        self.rounds(2)
        p.wait(5)
        self.rounds(3)
        msgs = [m for m in self.inbox() if m["kind"] == "alert"]
        self.assertEqual(len(msgs), 1, [m["subject"] for m in self.inbox()])
        self.assertIn("gone before", msgs[0]["body"])
        self.assertFalse(os.path.exists(os.path.join(self.home, "watches", "pid%d.json" % p.pid)))   # closed

    def test_slow_but_alive_no_alert_overdue_once(self):
        log = os.path.join(self.tmp, "busy.log")
        p = self.start([sys.executable, "-c", "print('start', flush=True)\nwhile True: pass"], log)
        time.sleep(0.3)
        self.fake_job("busy-1", p, log)
        self.pw("add", "--job", "busy-1", "--owner", "tester", "--heartbeat", "2s", "--cpu", "2s", "--expect", "2s")
        self.rounds(8)
        kinds = [(m["kind"], m["subject"]) for m in self.inbox()]
        self.assertFalse([k for k in kinds if k[0] == "alert"], kinds)
        self.assertEqual(len([k for k in kinds if "OVERDUE" in k[1]]), 1, kinds)

    def test_exit0_without_output(self):
        log = os.path.join(self.tmp, "out.log")
        p = self.start(["sleep", "30"], log)
        j = self.fake_job("out-1", p, log)
        self.pw("add", "--job", "out-1", "--owner", "tester", "--out", os.path.join(self.tmp, "result.fst"))
        self.rounds(1)
        j.update(status="done", exit_code=0, ended=dt.datetime.now(dt.timezone.utc).isoformat())
        json.dump(j, open(os.path.join(self.home, "jobs", "out-1.json"), "w"))
        self.env["PW_MISS_SAMPLES"] = "1"
        self.rounds(1)
        msgs = [m for m in self.inbox() if m["kind"] == "alert"]
        self.assertEqual(len(msgs), 1, [m["subject"] for m in self.inbox()])
        self.assertIn("MISSING", msgs[0]["body"])

    def test_auto_watch_skips_services(self):
        log = os.path.join(self.tmp, "svc.log")
        p = self.start(["sleep", "30"], log)
        self.fake_job("ops-digest", p, log); self.fake_job("real-job", p, log)
        self.pw("once")
        ids = sorted(os.path.basename(f)[:-5] for f in glob.glob(os.path.join(self.home, "watches", "*.json"))
                     if not f.endswith("health.json"))
        self.assertEqual(ids, ["real-job"])

    def test_stage_heartbeat_exact_rule(self):
        """pipeline stage heartbeat: a stage in phase 'round' for > window whose pid subtree uses 0 CPU."""
        sess = os.path.join(self.tmp, "NGS_pipeline", "session_logs", time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()) + ".1")
        os.makedirs(os.path.join(sess, "stage_heartbeat"))
        fifo = os.path.join(self.tmp, "fifo3"); os.mkfifo(fifo)
        log = os.path.join(self.tmp, "pipe.log")
        # job = parent bash printing checklist lines forever (log keeps growing) + a hung 'stage' child
        stamp = "2026-11-30 09:00:00"
        open(os.path.join(sess, "checklist.txt"), "w").write("Pipeline status as of %s (running)\n" % stamp)
        p = self.start(["bash", "-c", "(read x < %s) & busy=1; while true; do echo '[>] pipe_counts 27/117 studies done -- "
                        "active: S1 (32 samples, no per-sample progress tracked for this stage, 5.8 studies/hr)'; "
                        "echo 'Pipeline status as of %s (running)'; sleep 0.2; done" % (fifo, stamp)], log)
        time.sleep(0.5)
        kids = open("/proc/%d/task/%d/children" % (p.pid, p.pid)).read().split()
        stage_pid = int(kids[0])
        json.dump({"stage": "pipe_counts", "pid": stage_pid, "phase": "round", "round": 5, "study": "S1", "done": 27,
                   "total": 117, "time": time.time() - 3}, open(os.path.join(sess, "stage_heartbeat", "pipe_counts.json"), "w"))
        self.fake_job("pipe-1", p, log)
        self.env["PW_SESSION_GLOBS"] = os.path.join(self.tmp, "NGS_pipeline", "session_logs")
        self.pw("add", "--job", "pipe-1", "--owner", "tester", "--heartbeat", "1h", "--pipeline")
        sp = json.load(open(os.path.join(self.home, "watches", "pipe-1.json")))
        sp["checks"][1]["stage_stall_min"] = 2 / 60.0
        json.dump(sp, open(os.path.join(self.home, "watches", "pipe-1.json"), "w"))
        self.rounds(5)
        msgs = [m for m in self.inbox() if m["kind"] == "alert"]
        self.assertEqual(len(msgs), 1, [m["subject"] for m in self.inbox()])
        self.assertIn("pipe_counts", msgs[0]["body"]); self.assertIn("stage heartbeat (exact)", msgs[0]["body"])
        self.assertIn("kill the WHOLE job process tree", msgs[0]["body"])


@unittest.skipUnless(os.path.exists(W05G_LOG) and os.path.isdir(W05G_SESSION), "w05g log/session not present")
class ReplayW05g(unittest.TestCase):
    def test_pipe_counts_hang_detected_while_log_grows(self):
        sys.path.insert(0, SRC)
        import progress_watch as P
        text = open(W05G_LOG, encoding="utf8", errors="replace").read()
        blocks = re.split(r"(?m)^(?=Pipeline status as of )", text)
        st, pst = {"session_dir": W05G_SESSION, "session_checked": 9e18}, {}
        hang = dt.datetime(2026, 11, 30, 9, 52, tzinfo=dt.timezone.utc).timestamp()
        fired_at, other_fire = None, []
        for b in blocks:
            m = re.match(r"Pipeline status as of ([\d-]+ [\d:]+)", b)
            if not m:
                P.pipeline_feed(pst, b, 0); continue
            now = dt.datetime.strptime(m[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()
            # the checklist block printed *before* this status line belongs to now; feeding the whole chunk is close enough
            P.pipeline_feed(pst, b, now)
            # fake stage worker: busy until 09:52, then 0 CPU (the observed signature)
            st["fake_idle_forks"] = {"1": max(0.0, now - hang)}
            key, ok, txt = P.pipeline_check("c1:pipeline", {"stage_stall_min": 30}, {}, None, st, pst, set(), {}, now, 1.0, "")
            if ok is False and fired_at is None:
                fired_at, fired_txt = now, txt
            if ok is False and "pipe_counts" not in txt.split(";")[0]:
                other_fire.append(txt)
        self.assertIsNotNone(fired_at, "never fired")
        when = dt.datetime.fromtimestamp(fired_at, dt.timezone.utc)
        self.assertTrue(dt.datetime(2026, 11, 30, 10, 15, tzinfo=dt.timezone.utc) <= when <=
                        dt.datetime(2026, 11, 30, 10, 40, tzinfo=dt.timezone.utc), (when, fired_txt))
        self.assertIn("pipe_counts", fired_txt)
        self.assertIn("loop_diag: pipe_counts silent", fired_txt)
        print("\nreplay: fired at %s: %s" % (when.strftime("%H:%M"), fired_txt[:300]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
