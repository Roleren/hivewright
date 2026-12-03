#!/usr/bin/env bash
# Usage: run_r.sh LOG SCRIPT.R [R arguments...]
# Keep the job's working directory, resource claim, and TMPDIR setup in its launcher.
set -euo pipefail
if (( $# < 2 )); then
    printf 'Usage: %s LOG SCRIPT.R [R arguments...]\n' "$0" >&2
    exit 2
fi

log=$1
shift
reaper=${JOB_REAPER:-$(dirname -- "${BASH_SOURCE[0]}")/job_reaper.py}
exec python3 "$reaper" --log "$log" -- env -u LC_ALL Rscript "$@"
