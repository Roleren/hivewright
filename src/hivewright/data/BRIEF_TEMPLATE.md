# Brief {TASK_ID} ({DATE} UTC, from {FROM})

## Goal
{GOAL}

## Inputs
{INPUTS}

## Output folder
`{OUT}` (write everything here; create it if missing).

## Constraints for this task
{CONSTRAINTS}

## Standard rules (every sub-agent)
- The AGENTS.md / CLAUDE.md files of the folders you work in apply.
- Look before you compute: run 2-3 `hivewright hm "<words>"` queries (earlier scripts, reports, stored data products)
  before deriving anything from scratch.
- Absolute paths only. No unbounded recursive `find`/`ls -R`/`du` on large data trees: use known paths, `hm`, or a depth limit.
- Memory: before anything heavy, reserve capacity with `hivewright budget claim --owner <group> --mem <GB>`.
- Process checks: `pgrep -f "[s]cript_name"` (the bracket stops pgrep matching itself); never kill a pid you did not
  start without checking its command line; stop jobs by their whole process tree.
- Do not edit a script that a running job uses (`hivewright jobstat`).
- No pushes, no messages to people, no writes outside the output folder unless this brief says so.
- Long work (> 5 min): queue it with `hivewright sync job add ... --notify <you>` instead of waiting in a shell.

## Report contract (required)
When done, write `{OUT}/RESULT.txt` in exactly this form, at most 15 lines:
```
STATUS: DONE | PARTIAL | FAILED | BLOCKED
ANSWER: <the answer in at most 5 lines; continuation lines start with two spaces>
NUMBERS: <absolute path of a tsv/csv with the numbers, or ->
FILES: <absolute paths of the main outputs, separated by ' ; '>
OPEN: <what is unresolved or needs a decision, or ->
NEXT: <the next concrete step, or ->
```
Then check it: `hivewright brief check {OUT}` (must print `RESULT OK`), and hand back the SAME text as your final
report (no other summary). Details belong in files under `{OUT}`, not in the report.
