#!/usr/bin/env python3
"""brief.py - sub-agent brief + RESULT.txt report contract (token plan 2026-11-30, PLAN point 6; TODO item "7").

The master no longer types the standard rules into every Agent prompt (output tokens) and no longer re-summarises
reports. brief.py writes <out>/BRIEF.md from prompts/BRIEF_TEMPLATE.md and prints a ONE-LINE prompt to pass to the
Agent tool; the sub-agent writes <out>/RESULT.txt in fixed fields and hands back the same <= 15 lines.

  brief.py new <task-id> --goal "..." --out DIR [--inputs "a; b"] [--constraints "..."] [--kind collect|explore|
               review|design|code] [--from coordinator] [--force]
        -> writes DIR/BRIEF.md, prints MODEL + PROMPT lines (the PROMPT line is what goes into the Agent call)
  brief.py check DIR|RESULT.txt   -> "RESULT OK" + the result (exit 0), or the problems (exit 1; 2 = no file)
  brief.py line DIR|RESULT.txt    -> one line for the board / doc: "<task> STATUS: answer head (path)"

Contract (RESULT.txt, at most 15 lines, fields in this order, each once):
  STATUS: DONE|PARTIAL|FAILED|BLOCKED ; ANSWER: (<= 5 lines incl. continuation lines starting with two spaces) ;
  NUMBERS: path or - ; FILES: paths ' ; '-separated ; OPEN: text or - ; NEXT: text or -
"""
import argparse, os, re, sys
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402
from datetime import datetime, timezone

D = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = next((t for t in (os.path.join(C.INSTANCE, "prompts", "BRIEF_TEMPLATE.md"),
                             os.path.join(C.PKG, "data", "BRIEF_TEMPLATE.md")) if os.path.isfile(t)),
                os.path.join(C.PKG, "data", "BRIEF_TEMPLATE.md"))   # instance copy (site rules) wins
FIELDS = ["STATUS", "ANSWER", "NUMBERS", "FILES", "OPEN", "NEXT"]
STATUSES = {"DONE", "PARTIAL", "FAILED", "BLOCKED"}
MAX_LINES, MAX_ANSWER = 15, 5
# model cascade (PLAN point 6): bulk reading on cheaper models, judgement on the main model
MODEL = {"collect": "haiku", "explore": "sonnet", "review": "inherit", "design": "inherit", "code": "inherit"}


def bullets(s):
    items = [x.strip() for x in re.split(r"\s*;\s*|\n", s or "") if x.strip()]
    return "\n".join(f"- {x}" for x in items) if items else "- (none given)"


def render(task, goal, out, inputs="", constraints="", frm=C.COORDINATOR, now=None, template=TEMPLATE):
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    t = open(template, encoding="utf8").read()
    vals = {"TASK_ID": task, "DATE": now, "FROM": frm, "GOAL": goal.strip(), "INPUTS": bullets(inputs),
            "CONSTRAINTS": bullets(constraints), "OUT": out}
    for k, v in vals.items():
        t = t.replace("{" + k + "}", v)
    left = re.findall(r"\{[A-Z_]+\}", t)
    if left:
        raise ValueError(f"unfilled template fields: {left}")
    return t


def cmd_new(a):
    if not re.match(r"^[A-Za-z0-9][\w.-]{0,63}$", a.task):
        sys.exit("task id: letters, digits, '_', '-', '.' (max 64)")
    out = os.path.abspath(os.path.expanduser(a.out))
    os.makedirs(out, exist_ok=True)
    p = os.path.join(out, "BRIEF.md")
    if os.path.exists(p) and not a.force:
        sys.exit(f"{p} exists (use --force to overwrite)")
    txt = render(a.task, a.goal, out, a.inputs, a.constraints, a.frm)
    tmp = p + ".tmp"
    open(tmp, "w", encoding="utf8").write(txt)
    os.replace(tmp, p)
    model = MODEL.get(a.kind, "inherit")
    goal1 = " ".join(a.goal.split())
    goal1 = goal1 if len(goal1) <= 160 else goal1[:159] + "…"
    print(f"BRIEF {p} ({txt.count(chr(10))} lines)")
    print("MODEL: " + (f'{model} (pass model="{model}" to the Agent call)' if model != "inherit" else "inherit (main model)"))
    print(f"PROMPT: Task {a.task}: {goal1} Read {p} and follow it exactly; finish with RESULT.txt as it says.")


def parse(text):
    """-> (fields dict, problems list). Fields hold the value text (ANSWER may span lines)."""
    probs, f, cur = [], {}, None
    lines = [l.rstrip() for l in text.strip("\n").split("\n")]
    if len(lines) > MAX_LINES:
        probs.append(f"{len(lines)} lines (max {MAX_LINES})")
    for i, l in enumerate(lines, 1):
        m = re.match(r"^([A-Z]+):\s?(.*)$", l)
        if m and m.group(1) in FIELDS:
            k = m.group(1)
            if k in f:
                probs.append(f"line {i}: {k} given twice")
            f[k] = m.group(2).strip()
            cur = k
        elif l.startswith("  ") and cur:
            f[cur] += "\n" + l.strip()
        elif l.strip() == "" or l.strip() == "```":
            continue
        else:
            probs.append(f"line {i}: not a field or continuation: {l[:60]}")
    for k in FIELDS:
        if k not in f:
            probs.append(f"missing {k}")
        elif not f[k].strip():
            probs.append(f"{k} is empty (use - for none)")
    seen = list(dict.fromkeys(m.group(1) for m in (re.match(r"^([A-Z]+):", l) for l in lines) if m and m.group(1) in FIELDS))
    if seen != [k for k in FIELDS if k in seen]:
        probs.append("fields out of order (STATUS ANSWER NUMBERS FILES OPEN NEXT)")
    st = f.get("STATUS", "").split()[0].upper() if f.get("STATUS", "").strip() else ""
    if "STATUS" in f and st not in STATUSES:
        probs.append(f"STATUS must be one of {'|'.join(sorted(STATUSES))}")
    if "ANSWER" in f and len(f["ANSWER"].split("\n")) > MAX_ANSWER:
        probs.append(f"ANSWER has {len(f['ANSWER'].split(chr(10)))} lines (max {MAX_ANSWER})")
    for k in ("NUMBERS", "FILES"):
        for pth in [x.strip() for x in f.get(k, "").split(";") if x.strip() and x.strip() != "-"]:
            if not pth.startswith("/"):
                probs.append(f"{k}: not an absolute path: {pth[:60]}")
            elif not os.path.exists(pth):
                probs.append(f"{k}: does not exist: {pth[:80]}")
    return f, probs


def locate(arg):
    p = os.path.abspath(os.path.expanduser(arg))
    return os.path.join(p, "RESULT.txt") if os.path.isdir(p) else p


def cmd_check(a):
    p = locate(a.path)
    if not os.path.exists(p):
        print(f"NO RESULT: {p}")
        return 2
    text = open(p, encoding="utf8", errors="replace").read()
    _, probs = parse(text)
    if probs:
        print(f"RESULT BAD {p}:")
        for x in probs:
            print("  - " + x)
        return 1
    print(f"RESULT OK {p}")
    print(text.strip("\n"))
    return 0


def cmd_line(a):
    p = locate(a.path)
    try:
        f, probs = parse(open(p, encoding="utf8", errors="replace").read())
    except OSError:
        print(f"{os.path.basename(os.path.dirname(p))} NO RESULT ({p})")
        return 2
    task = os.path.basename(os.path.dirname(p))
    ans = " ".join(f.get("ANSWER", "?").split())
    ans = ans if len(ans) <= 140 else ans[:139] + "…"
    print(f"{task} {f.get('STATUS', '?').split()[0] if f.get('STATUS') else '?'}: {ans} ({p})" + (" [contract: %d problems]" % len(probs) if probs else ""))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    n = sp.add_parser("new")
    n.add_argument("task"); n.add_argument("--goal", required=True); n.add_argument("--out", required=True)
    n.add_argument("--inputs", default=""); n.add_argument("--constraints", default="")
    n.add_argument("--kind", choices=sorted(MODEL), default="review"); n.add_argument("--from", dest="frm", default=C.COORDINATOR)
    n.add_argument("--force", action="store_true")
    c = sp.add_parser("check"); c.add_argument("path")
    l = sp.add_parser("line"); l.add_argument("path")
    a = ap.parse_args(argv)
    if a.cmd == "new":
        return cmd_new(a) or 0
    return cmd_check(a) if a.cmd == "check" else cmd_line(a)


if __name__ == "__main__":
    sys.exit(main())
