#!/usr/bin/env python3
"""recall <words...>  -- one command before acting: what do we already know / have about this?

Sections (zero LLM tokens, a few seconds):
  RULES     matching lines from the rule files ([recall].rule_globs: skills, AGENTS.md, ...) and the agent memory notes
  DONE      hivemind catalog hits (earlier analyses, scripts, tasks, figures, functions, stored data products)
  CODE      C/C++ sources in the [recall].code_roots checkouts whose path or content matches (is there a fast version?)
  VERSIONS  for [recall].packages named in the query: installed version, staged libs, checkout HEAD
Options: -n N (lines per section, default 8), --no-code (skip the source grep).
"""
import os, re, subprocess, sys, glob
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
HM = [sys.executable, os.path.join(HERE, "hm.py")]
CODE_ROOTS = [os.path.expanduser(p).rstrip("/") for p in C.CODE_ROOTS]
PKGS = {p.lower(): p for p in C.PACKAGES}


def rule_files():
    out = []
    for g in list(C.RULE_GLOBS) + [os.path.join(C.MEMORY_DIR, "*.md")]:
        g = os.path.expanduser(g)
        out += sorted(glob.glob(g if os.path.isabs(g) else os.path.join(C.WORKSPACE, g)))
    return list(dict.fromkeys(out))


RULE_FILES = rule_files()
STOP = {"should", "be", "this", "that", "what", "how", "why", "are", "can", "could", "would", "will", "you", "me", "my", "our", "not", "all", "if", "so", "but", "from", "as", "at", "by", "was", "were", "has", "had", "please", "now", "then", "there", "the", "a", "an", "of", "for", "to", "in", "on", "and", "or", "is", "do", "we", "have", "vs", "with", "it"}


def words(args):
    return [w for w in re.findall(r"[A-Za-z0-9_.+-]+", " ".join(args).lower()) if w not in STOP and len(w) > 1]


def rules(ws, n):
    import math
    lines_all = []
    for f in RULE_FILES:
        try:
            lines = open(f, errors="replace").read().splitlines()
        except OSError:
            continue
        lines_all += [(f, i, l) for i, l in enumerate(lines, 1) if l.strip()]
    low = [l.lower() for _, _, l in lines_all]
    N = len(low) or 1
    idf = {w: math.log(N / (1 + sum(1 for l in low if w in l))) for w in ws}
    hits = []
    for (f, i, line), l in zip(lines_all, low):
        m = [w for w in ws if w in l]
        score = sum(idf[w] for w in m)
        if m and (len(m) >= 2 or idf[m[0]] > 4.5):
            hits.append((score, f, i, line.strip()))
    hits = sorted(hits, key=lambda h: -h[0])[:n]
    for s, f, i, line in hits:
        print(f"  {f.replace(HOME, '~')}:{i}: {line[:220]}")
    if not hits:
        print("  (no rule lines matched; if this is a labelling/processing decision, say so and ask)")


def done(q, n):
    try:
        out = subprocess.run(HM + ["--all", "-n", str(n), q], capture_output=True, text=True, timeout=60).stdout
        print("\n".join("  " + l for l in out.strip().splitlines()[: n + 2]) or "  (no catalog hits)")
    except Exception as e:
        print(f"  (hm failed: {e})")


def code(ws, n):
    roots = [r + "/src" if os.path.isdir(r + "/src") else r for r in CODE_ROOTS if os.path.isdir(r)]
    generic = {"there", "version", "faster", "speed", "function", "implement", "implemented", "rewrite", "feature", "package", "runtime", "optimise", "optimize", "algorithm", "where", "which"}
    pat = "|".join(re.escape(w) for w in ws if len(w) > 4 and w not in generic)
    if not roots or not pat:
        print("  (nothing to search)"); return
    try:
        out = subprocess.run(["grep", "-rilE", "--include=*.c", "--include=*.cpp", "--include=*.h", "--include=*.hpp",
                              pat] + roots, capture_output=True, text=True, timeout=30).stdout.split()
    except Exception:
        out = []
    for f in out[:n]:
        print("  " + f.replace(HOME, "~"))
    if not out:
        print("  (no C/C++ source mentions these words in " + ", ".join(os.path.basename(r[:-4] if r.endswith("/src") else r) for r in roots) + ")")


def desc_version(path):
    try:
        for l in open(path):
            if l.startswith("Version:"):
                return l.split(":", 1)[1].strip()
    except OSError:
        return None


def versions(ws):
    found = [PKGS[w] for w in ws if w in PKGS]
    if not found:
        return False
    print("VERSIONS (check what your runtime actually loads: packageVersion() in that R session)")
    for p in dict.fromkeys(found):
        site = next((v for v in (desc_version(os.path.join(os.path.expanduser(L), p, "DESCRIPTION")) for L in C.RECALL_SITE_LIBS) if v), None)
        staged = sorted({f"{os.path.basename(os.path.dirname(os.path.dirname(d)))}={desc_version(d)}"
                         for g in C.RECALL_STAGED_GLOBS for d in glob.glob(os.path.join(os.path.expanduser(g), p, "DESCRIPTION"))})
        co = next((r for r in CODE_ROOTS if os.path.basename(r) == p), "")
        head = ""
        if co and os.path.isdir(f"{co}/.git"):
            head = subprocess.run(["git", "-C", co, "log", "-1", "--format=%h %cs %s"],
                                  capture_output=True, text=True).stdout.strip()[:90]
        print(f"  {p}: installed {site}; checkout {desc_version(f'{co}/DESCRIPTION') if co else None} @ {head or '-'}")
        if staged:
            print(f"    staged libs: {', '.join(staged[-4:])}")
    return True


def main():
    a = sys.argv[1:]
    n, docode = 8, True
    if "-n" in a:
        i = a.index("-n"); n = int(a[i + 1]); del a[i:i + 2]
    if "--no-code" in a:
        a.remove("--no-code"); docode = False
    if not a:
        print(__doc__); sys.exit(1)
    ws = words(a)
    print("RULES (rule files, skills, memory, AGENTS.md)"); rules(ws, n)
    print("DONE BEFORE (hivemind: analyses, scripts, functions, products)"); done(" ".join(a), n)
    codeish = {"c++", "cpp", "rcpp", "fast", "faster", "speed", "slow", "implement", "implemented", "function", "rewrite",
               "optimise", "optimize", "runtime", "version", "package", "code", "feature", "bug", "algorithm"}
    if docode and (codeish & set(ws)):
        print("CODE (C/C++ in the code roots: is there a fast version?)"); code(ws, min(n, 6))
    versions(ws)


if __name__ == "__main__":
    main()
