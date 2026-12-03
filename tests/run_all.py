#!/usr/bin/env python3
"""Run every test file in its own process (several modules read their config at import time, as in production).
Usage: python3 tests/run_all.py [-v]"""
import glob, os, shutil, subprocess, sys, tempfile

here = os.path.dirname(os.path.abspath(__file__))
root = os.path.dirname(here)
boot = ("import os, runpy, sys; sys.path.insert(0, %r); import tests; f = sys.argv[1]; sys.argv = [f] + sys.argv[2:]; "
        "runpy.run_path(f, run_name='__main__')" % root)
# one temp base per run (under HIVEWRIGHT_TEST_TMP or the system default), removed at the end: every test's own
# mkdtemp and fixture lands inside it
base = os.environ.get("HIVEWRIGHT_TEST_TMP") or None
if base:
    os.makedirs(base, exist_ok=True)
run_tmp = tempfile.mkdtemp(prefix="hivewright-run-", dir=base)
env = dict(os.environ, HIVEWRIGHT_TEST_TMP=run_tmp, TMPDIR=run_tmp)
bad = []
for f in sorted(glob.glob(os.path.join(here, "test_*.py"))):
    r = subprocess.run([sys.executable, "-c", boot, f] + sys.argv[1:], capture_output=True, text=True, cwd=root, timeout=900, env=env)
    tail = [l for l in (r.stderr + r.stdout).splitlines() if l.startswith(("Ran ", "OK", "FAILED"))]
    print("%-32s %s" % (os.path.basename(f), " | ".join(tail) or "rc=%d" % r.returncode))
    if r.returncode:
        bad.append(f); sys.stderr.write(r.stderr[-4000:])
shutil.rmtree(run_tmp, ignore_errors=True)
print("ALL PASSED" if not bad else "FAILED: " + ", ".join(map(os.path.basename, bad)))
sys.exit(1 if bad else 0)
