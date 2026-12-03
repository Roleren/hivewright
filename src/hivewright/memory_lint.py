#!/usr/bin/env python3
"""Lint the coordinator auto-memory directory (no tokens, read-only).

Checks: every MEMORY.md index line points to an existing file; every topic file is in the index;
frontmatter (name, description, metadata.type) present and name == file stem; topic files > 6 KB;
MEMORY.md > 4 KB; index lines > 120 chars; dead [[links]] in any file; RULES block present.
memory_archive/ (history, not loaded) is ignored except for dead-link targets.

Usage: memory_lint.py [MEMORY_DIR]   exit 0 = clean, 1 = errors, 2 = warnings only
"""
import re
import sys
from pathlib import Path
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

DEFAULT = Path(C.MEMORY_DIR)
FILE_WARN = 6 * 1024
INDEX_MAX = 4 * 1024
LINE_MAX = 120

LINK_MD = re.compile(r"\[[^\]]*\]\(([^)]+\.md)\)")
LINK_WIKI = re.compile(r"\[\[([^\]]+)\]\]")


def frontmatter(text):
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        return None
    fm = m.group(1)
    out = {}
    n = re.search(r"^name:\s*(.+)$", fm, re.M)
    d = re.search(r"^description:\s*(.+)$", fm, re.M)
    t = re.search(r"^metadata:\s*\n\s+type:\s*(\S+)", fm, re.M)
    out["name"] = n.group(1).strip().strip('"') if n else None
    out["description"] = d.group(1).strip() if d else None
    out["type"] = t.group(1).strip() if t else None
    return out


def main():
    mdir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    errors, warns = [], []
    index = mdir / "MEMORY.md"
    if not index.exists():
        print(f"ERROR no MEMORY.md in {mdir}")
        return 1
    topics = {p.stem: p for p in mdir.glob("*.md") if p.name != "MEMORY.md"}
    itext = index.read_text()
    isize = len(itext.encode())
    if isize > INDEX_MAX:
        warns.append(f"MEMORY.md is {isize} B (> {INDEX_MAX})")

    indexed = set()
    for no, line in enumerate(itext.splitlines(), 1):
        if len(line) > LINE_MAX:
            warns.append(f"MEMORY.md:{no} line {len(line)} chars (> {LINE_MAX})")
        if not line.startswith("- "):
            continue
        targets = [Path(t).stem for t in LINK_MD.findall(line)]
        # an index line starts with a link; [[x]] at the start counts as the entry
        w = re.match(r"- \[\[([^\]]+)\]\]", line)
        if w:
            targets.append(w.group(1))
        for t in targets:
            indexed.add(t)
            if t not in topics:
                errors.append(f"MEMORY.md:{no} points to missing file {t}.md")
    for stem in sorted(set(topics) - indexed):
        errors.append(f"{stem}.md not in the MEMORY.md index")

    archive = {p.stem for p in (mdir / "memory_archive").glob("*.md")} if (mdir / "memory_archive").is_dir() else set()
    for stem, p in sorted(topics.items()):
        text = p.read_text()
        size = len(text.encode())
        if size > FILE_WARN:
            warns.append(f"{p.name} is {size} B (> {FILE_WARN})")
        fm = frontmatter(text)
        if fm is None:
            errors.append(f"{p.name}: no frontmatter")
        else:
            for k in ("name", "description", "type"):
                if not fm.get(k):
                    errors.append(f"{p.name}: frontmatter lacks {k}")
            if fm.get("name") and fm["name"] != stem:
                errors.append(f"{p.name}: frontmatter name '{fm['name']}' != file name")
        if "**RULES (current)**" not in text:
            warns.append(f"{p.name}: no '**RULES (current)**' block")
    for p in [index] + list(topics.values()):
        for no, line in enumerate(p.read_text().splitlines(), 1):
            for t in LINK_WIKI.findall(line):
                if t not in topics and t not in archive:
                    errors.append(f"{p.name}:{no} dead link [[{t}]]")

    total = sum(len(p.read_bytes()) for p in mdir.glob("*.md"))
    for e in errors:
        print("ERROR", e)
    for w in warns:
        print("WARN ", w)
    print(f"memory_lint: {len(topics)} topic files, MEMORY.md {isize} B, loaded-dir total {total} B, "
          f"{len(errors)} errors, {len(warns)} warnings")
    return 1 if errors else (2 if warns else 0)


if __name__ == "__main__":
    sys.exit(main())
