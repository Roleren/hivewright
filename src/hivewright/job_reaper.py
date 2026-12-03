#!/usr/bin/env python3
"""Run one foreground command and collect the descendants it leaves behind."""

import argparse
import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

GRACE = 1.0
POLL = 0.05
FORWARDED = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
PR_SET_CHILD_SUBREAPER = 36


def become_subreaper():
    if not (hasattr(os, "pidfd_open") and hasattr(os, "P_PIDFD")
            and hasattr(signal, "pidfd_send_signal")):
        raise OSError("job reaping requires Linux pidfd support")
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    children.read_text()
    # Check the running kernel before starting the payload.
    fd = os.pidfd_open(os.getpid())
    os.close(fd)
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
    return children


def signal_children(children, sig, sent, output):
    for item in children.read_text().split():
        pid = int(item)
        if pid in sent:
            continue
        try:
            fd = os.pidfd_open(pid)
            try:
                # waitid verifies that this exact process is our child without
                # consuming its exit status. A reused PID cannot pass this check.
                if os.waitid(os.P_PIDFD, fd, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None:
                    signal.pidfd_send_signal(fd, sig)
            finally:
                os.close(fd)
        except (ChildProcessError, ProcessLookupError):
            continue
        except PermissionError as error:
            print(f"[job reaper] pid {pid}: {error}", file=output, flush=True)
        sent.add(pid)


def reap_descendants(children, output):
    deadline = time.monotonic() + GRACE
    sig, sent, reaped = signal.SIGTERM, set(), 0
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            if reaped:
                print(f"[job reaper] reaped {reaped} descendant(s)", file=output, flush=True)
            return
        if pid:
            reaped += 1
            sent.discard(pid)
        if time.monotonic() >= deadline:
            if sig == signal.SIGKILL:
                print(f"[job reaper] cleanup timed out after reaping {reaped} descendant(s)",
                      file=output, flush=True)
                return
            sig, sent = signal.SIGKILL, set()
            deadline = time.monotonic() + GRACE
            print("[job reaper] escalating remaining descendants to SIGKILL", file=output, flush=True)
        elif pid:
            continue
        # Re-scan as children exit and deeper descendants are adopted.
        signal_children(children, sig, sent, output)
        time.sleep(POLL)


def reap_adopted(children, main_pid):
    """Collect exited descendants adopted while the main command still runs (as subreaper we inherit every orphan;
    without this they stayed zombies until the job ended: 2026-11-30, 180+ under one job). Never touches main_pid,
    so Popen.wait() still gets the real exit code."""
    n = 0
    try:
        pids = children.read_text().split()
    except OSError:
        return 0
    for item in pids:
        pid = int(item)
        if pid == main_pid:
            continue
        try:
            if os.waitpid(pid, os.WNOHANG)[0]:
                n += 1
        except ChildProcessError:
            pass
    return n


def wait_main(proc, requested, children=None):
    cancel_deadline = None
    while True:
        if children is not None:
            reap_adopted(children, proc.pid)
        try:
            return proc.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            if requested and cancel_deadline is None:
                proc.send_signal(requested[0])
                cancel_deadline = time.monotonic() + GRACE
            elif cancel_deadline is not None and time.monotonic() >= cancel_deadline:
                proc.kill()
                cancel_deadline = float("inf")


def run(argv, *, output, cwd=None, env=None, stdin=None):
    """Supervise the only command launched by this dedicated, single-threaded process."""
    children = become_subreaper()
    requested = []

    def request_stop(sig, _frame):
        if not requested:
            requested.append(sig)

    previous = {sig: signal.signal(sig, request_stop) for sig in FORWARDED}
    previous[signal.SIGCHLD] = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=stdin,
                                stdout=output, stderr=subprocess.STDOUT)
        code = wait_main(proc, requested, children)
        try:
            reap_descendants(children, output)
        except OSError as error:
            print(f"[job reaper] cleanup failed: {error}", file=output, flush=True)
        return code
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", required=True, help="append stdout and stderr to this file")
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    if not argv:
        parser.error("give the command after --")
    try:
        with open(args.log, "a") as output:
            code = run(argv, output=output)
    except OSError as error:
        print(f"[job reaper] cannot run: {error}", file=sys.stderr)
        return 127
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    sys.exit(main())
