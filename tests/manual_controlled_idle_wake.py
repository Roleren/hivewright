#!/usr/bin/env python3
"""One-shot controlled idle-wake test of the agent_sync -> codex queue bridge (agreed with codex-worker and the user,
2026-10-13). Single delivery, then the wake target is disabled. Records, separately:
  queue acceptance (codex queue exit code), actual turn start (new task_started in the rollout after submission),
  agent ack (token reply in coordinator's inbox / codex-worker's done box)."""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src", "hivewright"))
import agent_sync as A

TARGET, SENDER = "codex-worker", "coordinator"
THREAD = "01a12584-f824-7900-9fd4-e3969140af92"
ROLLOUT = "~/.codex/sessions/2026/10/10/rollout-2026-10-10T11-13-53-01a12584-f824-7900-9fd4-e3969140af92.jsonl"
TOKEN = "RNA-IDLE-WAKE-20261013-B"
REPORT = os.path.join(A.HOME, "controlled_idle_wake_test_report.json")
QUIET, ARM_TIMEOUT, RESULT_TIMEOUT = 30, 3600, 1200


def say(x):
    print("%s %s" % (A.now(), x), flush=True)


def rollout_events_after(t0):
    out = []
    with open(ROLLOUT, "rb") as f:
        f.seek(max(0, os.path.getsize(ROLLOUT) - 5_000_000))
        for line in f.read().decode(errors="replace").splitlines():
            if '"task_started"' in line or '"task_complete"' in line:
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                ts, typ = j.get("timestamp", ""), j.get("payload", {}).get("type")
                if typ in ("task_started", "task_complete") and ts >= t0:
                    out.append((ts, typ))
    return out


report = dict(test="controlled idle wake", token=TOKEN, thread=THREAD, started=A.now())
start = time.time()
# 1. armed by codex-worker: wake target registered with this exact thread and sender allowlisted
while True:
    rec = A.read_json(A.agent_path(TARGET), {})
    if rec.get("wake_thread") == THREAD and SENDER in rec.get("wake_allow", []):
        break
    if time.time() - start > ARM_TIMEOUT:
        report.update(result="NOT_ARMED"); A.write_json(REPORT, report); say("not armed, giving up"); sys.exit(1)
    time.sleep(5)
say("armed by %s" % TARGET)
# 2. observed idle: last turn event task_complete and rollout quiet for QUIET s
while not A.codex_thread_idle(ROLLOUT, QUIET):
    if time.time() - start > ARM_TIMEOUT:
        report.update(result="NEVER_IDLE"); A.write_json(REPORT, report); say("never idle"); sys.exit(1)
    time.sleep(5)
report["idle_observed"] = A.now(); say("thread idle observed")
# 3. one allowlisted request with the token
args = type("a", (), dict(sender=SENDER, to=TARGET, kind="request", needs_ack=True, reply_to=None, body_file=None,
                          subject="Controlled idle wake test %s" % TOKEN, ref=[],
                          body=("Controlled idle wake test agreed with the user. Only: read this message, ack it with the exact token "
                                "%s, record completion, and finish. No RNA restart, installs or other work." % TOKEN)))
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    A.cmd_send(args)
mid = buf.getvalue().strip()
report["message_id"] = mid; say("sent %s" % mid)
# 4. exactly one enabled bridge step, idle-gated
t_submit = A.now()
attempt = A.bridge_step(TARGET, True, 0, 1, "codex", out=say, idle_check=lambda: A.codex_thread_state(ROLLOUT, 0))
report["queue"] = attempt and {k: attempt.get(k) for k in ("status", "rc", "output", "time")}
# 5. disable the wake target immediately (single delivery)
rec = A.read_json(A.agent_path(TARGET), {})
rec.pop("wake_thread", None); A.write_json(A.agent_path(TARGET), rec)
report["wake_disabled"] = A.now(); say("wake target disabled")
if not attempt or attempt.get("status") != "SUBMITTED":
    report.update(result="QUEUE_NOT_ACCEPTED"); A.write_json(REPORT, report); say("queue not accepted"); sys.exit(1)
# 6. observe turn start and ack separately
deadline = time.time() + RESULT_TIMEOUT
while time.time() < deadline:
    ev = rollout_events_after(t_submit)
    if ev and "turn_started" not in report:
        starts = [e for e in ev if e[1] == "task_started"]
        if starts:
            report["turn_started"] = starts[0][0]; say("turn started %s" % starts[0][0])
    acks = [m for m in A.messages(SENDER) if m.get("reply_to") == mid and m.get("kind") == "ack"]
    done = A.read_json(os.path.join(A.box(TARGET, "done"), mid + ".json"), {})
    if acks or done.get("acked"):
        reply = (acks[0]["body"] if acks else done.get("ack_reply", ""))
        report.update(acked=done.get("acked") or acks[0]["time"], ack_reply=reply, token_ok=TOKEN in reply)
        ev = rollout_events_after(t_submit)
        report["turn_completed"] = next((e[0] for e in ev if e[1] == "task_complete" and e[0] >= report.get("turn_started", "")), None)
        break
    time.sleep(5)
report["result"] = ("PASS" if report.get("turn_started") and report.get("token_ok") else
                    "QUEUED_NO_TURN" if not report.get("turn_started") else "TURN_NO_TOKEN_ACK")
report["finished"] = A.now()
A.write_json(REPORT, report)
say("RESULT %s -> %s" % (report["result"], REPORT))
