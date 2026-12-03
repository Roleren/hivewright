# Where hivewright fits besides one data server

hivewright is useful wherever several AI agents (and people) share one machine or cluster, produce results that cost
hours of compute, and can step on each other: replacing a library under a running job, redoing last week's analysis,
reporting a number nobody can trace. The core handles messaging, locks, jobs, memory and guards. A field adds a
plugin for its own records and rules. Two fields stand out.

## 1. ML research labs running many training and evaluation agents

**Why it fits.** Agents launch training runs, sweeps and evals on shared GPUs. The recurring failures are the ones the
core already guards: two agents claim the same GPUs (resource budget), a dependency or tokenizer is upgraded under a
running job (install gate), a sweep is repeated because nobody found the earlier one (hivemind and recall), an agent
waits forever on a run that died (waiter lint, progress watch), and a metric is reported from a run that trained on
the eval data (a review rule, below).

**Plugin sketch** (`examples/plugins/ml_lab/`, working skeleton):

| Piece | What it does |
| --- | --- |
| `ml-runs` command | lists `<runs_dir>/<run>/run.json` with status, frozen eval set and last metric line |
| `recall_rules` eval_gate | when a prompt mentions checkpoints, evals, sweeps or leaderboards, injects: report a metric only for a registered run, against its frozen eval set |
| `config_defaults` | hivemind skips `checkpoints/` and `wandb/`, indexes `.parquet .safetensors .jsonl` as data |
| next steps | a `gpu` claim wrapper around the resource budget, a heartbeat writer for training loops (progress watch already reads `stage_heartbeat/*.json`), a run-registry product for `hm -k product "<run>"` |

## 2. Software monorepo teams (agents opening PRs and running CI)

**Why it fits.** Many agents edit one repository. Locks and leases serialise risky operations (lockfile bumps,
migrations, release branches), jobs run long test suites with a DONE handoff, the board shows who owns which change,
and the recall hook points a new agent at the existing helper before it writes a duplicate.

**Plugin sketch** (`monorepo`): a `pr-claims` command (one claim per path prefix, built on leased locks), a recall rule
"touching `<generated dir>` requires `make gen`, never hand edits", a `ci-job` runner wrapper that records the commit
under test in the job's handoff, and a stop-guard rule that refuses to end a turn with unpushed review comments.

Other candidates that fit the same shape: data-engineering / ETL operations (backfills as jobs, table locks, a lineage
catalog as the shared memory), computational chemistry and materials screening (docking or DFT campaigns as dependency
chains, results catalog), and clinical or genomics core facilities (sample-batch jobs, strict private-data rules in
runner preambles).
