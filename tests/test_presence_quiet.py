#!/usr/bin/env python3
"""presence_supervisor night-noise rules: unit tests (quiet hours, urgency, self-heal before paging, sub-agents).
Run: python3 tests/test_presence_quiet.py [-v]
Nothing is written outside a temp dir; notify() is captured, never sent."""
import datetime as dt, glob, importlib.util, json, os, shutil, sys, tempfile, unittest

SRC = os.environ.get("AGENT_SYNC_SRC") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright")
TMP = tempfile.mkdtemp(prefix="ps_quiet_")
os.environ["AGENT_SYNC_HOME"] = os.path.join(TMP, "state")
os.environ["AGENT_SYNC_EXTERNAL"] = os.path.join(TMP, "mail")
os.makedirs(os.path.join(TMP, "mail", "tool"))
sys.path.insert(0, SRC)
import agent_sync as A   # noqa: E402


def load(name, path):
    import importlib.machinery
    spec = importlib.util.spec_from_file_location(name, path, loader=importlib.machinery.SourceFileLoader(name, path))
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


NEW = load("ps_new", os.path.join(SRC, "presence_supervisor.py"))
iso = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(microsecond=0).isoformat()
ts = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class Clock:
    t = 0.0


def install_clock(mod):
    """simulated time for A and the supervisor module"""
    class T:
        time = staticmethod(lambda: Clock.t)
        sleep = staticmethod(lambda s: None)
    mod.time = T
    A.now = lambda: iso(Clock.t)
    A.age_s = lambda s: (Clock.t - ts(s)) if s else float("inf")
    mod.sync_tool_copy = lambda: None
    mod.check_zombies = lambda st, dry: "Zombie processes: 0"
    mod.check_usage = lambda st, dry: ""
    sent = []
    mod.notify = lambda text, discord, dry: sent.append((iso(Clock.t), "DISCORD" if discord else "inbox", text))
    if hasattr(mod, "log"):
        mod.log = lambda text: None
    return sent


def write_agent(agent, tool, hb_t):
    A.write_json(A.agent_path(agent), dict(agent=agent, tool=tool, heartbeat=iso(hb_t), registered="2026-11-01T00:00:00+00:00"))


def put(agent, m, sub="new"):
    A.write_json(os.path.join(A.box(agent, sub), m["id"] + ".json"), m)


def clear():
    shutil.rmtree(os.environ["AGENT_SYNC_HOME"], ignore_errors=True)


class Units(unittest.TestCase):
    def setUp(self):
        clear(); self.sent = install_clock(NEW)

    def msg(self, mid_t, frm, subj, kind="handoff", na=False):
        return dict(id=dt.datetime.fromtimestamp(mid_t, dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-%06x" % int(mid_t % 1e6),
                    time=iso(mid_t), **{"from": frm}, kind=kind, subject=subj, needs_ack=na, body="")

    def test_quiet_hours(self):
        self.assertTrue(NEW.quiet_now(ts("2026-12-02T02:00:00Z")))     # 03:00 Oslo
        self.assertFalse(NEW.quiet_now(ts("2026-12-02T08:00:00Z")))    # 09:00 Oslo Wednesday
        self.assertTrue(NEW.quiet_now(ts("2026-12-05T12:00:00Z")))     # Saturday

    def test_routine_done_held_not_stuck_but_failure_is(self):
        Clock.t = ts("2026-12-02T09:00:00Z")                           # daytime: paging allowed
        write_agent("coordinator", "claude", Clock.t - 20)
        done = self.msg(Clock.t - 20 * 60, "agent-sync-jobs", "JOB some-unknown-job-xyz DONE")
        put("coordinator", done)
        NEW.step(); self.assertEqual(self.sent, [], "a 20-min-old routine DONE must not alarm")
        fail = self.msg(Clock.t - 16 * 60, "agent-sync-jobs", "JOB some-unknown-job-xyz FAILED (exit 1)", kind="alert", na=True)
        put("coordinator", fail)
        NEW.step()
        self.assertEqual([s[1] for s in self.sent], ["inbox"], "urgent unread > 15 min: self-heal re-wake first")
        Clock.t += 31 * 60; write_agent("coordinator", "claude", Clock.t - 20); NEW.step()
        self.assertEqual([s[1] for s in self.sent], ["inbox", "DISCORD"], "still stuck after 30 min: page Owner")

    def test_deaf_night_deferred_unless_owner_waits(self):
        Clock.t = ts("2026-12-02T01:00:00Z")
        write_agent("coordinator", "claude", Clock.t - 3 * 3600)    # watcher dead for 3 h
        put("coordinator", self.msg(Clock.t - 3600, "agent-sync-jobs", "JOB x FAILED (exit 1)", kind="alert", na=True))
        NEW.step(); self.assertEqual(self.sent, [], "deaf at night: deferred to 08:00")
        Clock.t = ts("2026-12-02T07:01:00Z"); NEW.step()               # 08:01 Oslo
        self.assertEqual([s[1] for s in self.sent], ["DISCORD"])
        clear(); self.sent.clear()
        Clock.t = ts("2026-12-02T01:00:00Z")
        write_agent("coordinator", "claude", Clock.t - 3 * 3600)
        put("coordinator", self.msg(Clock.t - 700, "discord-owner", "Discord: status?", kind="request"))
        NEW.step(); self.assertEqual([s[1] for s in self.sent], ["DISCORD"], "Owner himself waits: page even at night")

    def test_subagent_unread_goes_to_inbox(self):
        Clock.t = ts("2026-12-02T10:00:00Z")
        write_agent("coordinator", "claude", Clock.t - 20)
        write_agent("sub-lead", "claude", Clock.t - 20)
        put("sub-lead", self.msg(Clock.t - 2 * 3600, "agent-sync-jobs", "JOB a DONE"))
        NEW.step(); self.assertEqual(self.sent, [], "routine DONE for a sub-agent: nothing")
        put("sub-lead", self.msg(Clock.t - 2 * 3600 + 5, "coordinator", "please integrate X", kind="request", na=True))
        NEW.step()
        self.assertEqual([s[1] for s in self.sent], ["inbox"]); self.assertIn("[sub-agent] sub-lead", self.sent[0][2])




if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
