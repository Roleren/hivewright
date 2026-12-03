#!/usr/bin/env python3
"""hivemind DATA-PRODUCTS catalog (zero LLM tokens). One row per stored product TYPE (not per folder).
Usage: products_build.py [--quiet] [--no-r]
Does nothing unless [hivemind].products_root is set. Reads HIVEMIND_DIR/products_spec.tsv (hand-written: scope, glob
pattern, title, contains, key, producer, tags; scope "abs" = absolute glob), then for every pattern
  - counts how many roots of that scope hold it (exact, cached directory listings); the roots of a scope come from
    [hivemind].product_scopes = {scope = [["label", "glob relative to products_root"], ...]} (default: scope "dir" =
    every subdirectory of products_root),
  - picks example files (roots matching [hivemind].products_prefer_regex first) and reads their header (csv/tsv/txt
    first line, json keys; fst/rds/qs column names via one Rscript call when [hivemind].products_r_probe = true),
and adds 'undocumented' rows for file patterns common in a sample of roots that no spec row covers.
Writes HIVEMIND_DIR/products.tsv (atomic). hm_build.py indexes it as row kind 'product' and reruns this script when
products.tsv is older than 24 h. Read-only on all data.
"""
import os, re, sys, glob, json, time, random, fnmatch, itertools, subprocess, collections, datetime as dt
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))))
import hw_config as C  # noqa: E402

BD = C.HM_PRODUCTS_ROOT.rstrip("/") if C.HM_PRODUCTS_ROOT else ""
SPEC = C.hm_data("products_spec.tsv")
OUT = C.hm_data("products.tsv")
RUN = re.compile(C.HM_PRODUCTS_RUN_REGEX) if C.HM_PRODUCTS_RUN_REGEX else None
PREFER = re.compile(C.HM_PRODUCTS_PREFER_REGEX, re.I) if C.HM_PRODUCTS_PREFER_REGEX else None
QUIET = "--quiet" in sys.argv
_LS = {}
runsub = lambda s: RUN.sub("<Run>", s) if RUN else s


def ls(d):
    if d not in _LS:
        try:
            _LS[d] = sorted(os.listdir(d))
        except OSError:
            _LS[d] = None
    return _LS[d]


def braces(p):
    """'a/{,u/}b{x,y}' -> ['a/bx', 'a/by', 'a/u/bx', 'a/u/by']"""
    parts = re.split(r"(\{[^{}]*\})", p)
    opts = [x[1:-1].split(",") if x.startswith("{") else [x] for x in parts]
    return ["".join(c) for c in itertools.product(*opts)]


def to_glob(p):
    return re.sub(r"<[^>]+>", "*", p)


def matches(root, raw, cap=3):
    """Paths below root matching the relative pattern raw (<x> = wildcard; a <Run> part never matches the 00_aggregated
    study files), using cached listings; at most cap."""
    cur = [root]
    rparts = [x for x in raw.split("/") if x]
    parts = [to_glob(x) for x in rparts]
    for i, part in enumerate(parts):
        nxt = []
        for d in cur:
            if any(ch in part for ch in "*?["):
                names = ls(d) or []
                nxt += [os.path.join(d, n) for n in names if fnmatch.fnmatchcase(n, part)
                        and not ("<Run>" in rparts[i] and n.startswith("00_"))]
            else:
                if i == len(parts) - 1:
                    names = ls(d)
                    if names is not None and part in names:
                        nxt.append(os.path.join(d, part))
                else:
                    nxt.append(os.path.join(d, part))
        cur = nxt
        if not cur:
            return []
    return cur[:cap]


def pref_key(name):
    return (0 if PREFER and PREFER.search(name) else 1, name.lower())


def roots():
    """{scope: [(label, root dir)]} from [hivemind].product_scopes (globs relative to products_root)."""
    R = collections.OrderedDict()
    scopes = C.HM_PRODUCT_SCOPES or {"dir": [["dir", "*"]]}
    for scope, entries in scopes.items():
        found = []
        for e in entries:
            lab, g = (e[0], e[1]) if isinstance(e, (list, tuple)) else (scope, e)
            for p in glob.glob(os.path.join(BD, g)):
                if os.path.isdir(p):
                    found.append((pref_key(os.path.basename(p)), lab, p))
        R[scope] = [(m, p) for _, m, p in sorted(found)]
    return R


def read_spec():
    rows = []
    for l in open(SPEC, encoding="utf-8"):
        if l.startswith("#") or l.startswith("scope\t") or not l.strip():
            continue
        x = l.rstrip("\n").split("\t")
        rows.append(dict(zip(["scope", "pattern", "title", "contains", "key", "producer", "tags"], x + [""] * (7 - len(x)))))
    return rows


def text_header(p):
    try:
        if os.path.isdir(p):
            names = ls(p) or []
            return "dir: " + ", ".join(sorted({runsub(n) for n in names})[:12]) + (f" ... ({len(names)} entries)" if len(names) > 12 else "")
        e = p.lower()
        if e.endswith(".json"):
            if os.path.getsize(p) > 2e6:
                return ""
            j = json.load(open(p))
            return "json keys: " + ", ".join(list(j)[:20]) if isinstance(j, dict) else ""
        if e.endswith((".csv", ".tsv", ".txt", ".out", ".log")) or os.path.basename(p).startswith("."):
            with open(p, encoding="utf-8", errors="replace") as f:
                h = f.readline().strip()
                if e.endswith(".txt") or e.endswith(".out"):
                    h += " | " + f.readline().strip()
            return h[:500]
    except Exception:
        return ""
    if e.endswith((".rds", ".qs", ".covqs", ".covrds", ".fst", ".ofst")):
        return None   # needs R
    return ""         # binary (bam, bigWig, fasta, gtf, ...): no header


R_PROBE = r'''
args <- commandArgs(TRUE); ps <- readLines(args[1])
one <- function(x) {
  if (is.data.frame(x)) return(sprintf("%s %d rows: %s", class(x)[1], nrow(x), paste(names(x), collapse = ",")))
  if (methods::is(x, "SummarizedExperiment")) return(sprintf("SummarizedExperiment %d x %d; assays %s; colData: %s", nrow(x), ncol(x),
      paste(SummarizedExperiment::assayNames(x), collapse = ","), paste(names(SummarizedExperiment::colData(x)), collapse = ",")))
  if (is.list(x) && !is.object(x)) {
    n <- names(x); f <- if (length(x)) one(x[[1]]) else ""
    return(sprintf("list of %d (%s); [[1]] %s", length(x), paste(head(basename(n), 4), collapse = ","), f))
  }
  if (isS4(x) && !is.list(x)) return(tryCatch(sprintf("%s (S4) length %d; names %s", class(x)[1], length(x), paste(head(names(x), 6), collapse = ",")), error = function(e) class(x)[1]))
  if (is.atomic(x)) return(sprintf("%s[%d]: %s", class(x)[1], length(x), paste(head(format(x), 4), collapse = ",")))
  out <- tryCatch(sprintf("%s length %d; names %s", class(x)[1], length(x), paste(head(names(x), 6), collapse = ",")), error = function(e) class(x)[1])
  out
}
for (p in ps) {
  r <- tryCatch({
    if (grepl("\\.(o?fst)$", p)) { m <- fst::metadata_fst(p); sprintf("fst %s rows: %s", format(m$nrOfRows, big.mark = ","), paste(m$columnNames, collapse = ",")) }
    else if (grepl("\\.(qs|covqs)$", p)) one(qs2::qs_read(p))
    else one(readRDS(p))
  }, error = function(e) paste("unreadable:", conditionMessage(e)))
  cat(p, "\t", gsub("[\t\n]", " ", substr(r, 1, 600)), "\n", sep = "")
}
'''


def r_headers(paths):
    if not paths or "--no-r" in sys.argv or not C.HM_PRODUCTS_R_PROBE:
        return {}
    tmpd = C.hm_data(".products_tmp")
    os.makedirs(tmpd, exist_ok=True)
    lst, scr = f"{tmpd}/paths.txt", f"{tmpd}/probe.R"
    open(lst, "w").write("\n".join(paths) + "\n")
    open(scr, "w").write(R_PROBE)
    try:
        r = subprocess.run(["nice", "-n", "19", "Rscript", "--vanilla", scr, lst], capture_output=True, text=True, timeout=900)
        out = {}
        for l in r.stdout.splitlines():
            if "\t" in l:
                p, v = l.split("\t", 1)
                out[p] = v.strip()
        return out
    except Exception as e:
        print("R probe failed:", e, file=sys.stderr)
        return {}


def size_ok(p):
    try:
        s = os.path.getsize(p)
    except OSError:
        return False
    e = p.lower()
    if e.endswith((".fst", ".ofst")):
        return True                       # metadata only
    return s < (30e6 if e.endswith((".qs", ".covqs")) else 5e6)


def discover(R, spec_globs, per_mod=None):
    """File patterns common in a seeded sample of roots that no spec glob covers -> [(scope, pattern, share, n, example)]."""
    per_mod = per_mod or {}
    rnd = random.Random(20261126)
    out = []
    for scope in R:
        if scope == "abs":
            continue
        bymod = collections.defaultdict(list)
        for m, p in R[scope]:
            bymod[m].append(p)
        for m, ps in bymod.items():
            pick = rnd.sample(ps, min(per_mod.get(m, 12), len(ps)))
            cnt, ex = collections.Counter(), {}
            for root in pick:
                seen = set()
                for dp, dn, fn in os.walk(root):
                    rel = os.path.relpath(dp, root)
                    dn[:] = [d for d in dn if "backup" not in d.lower() and not re.match(r"20\d{6}T", d)]
                    if rel.count(os.sep) >= 5 or len(fn) > 3000:
                        dn[:] = []
                        if len(fn) > 3000:
                            continue
                    for f in fn:
                        g = runsub(f)
                        g = re.sub(r"part\d+", "part<N>", g)
                        bn = os.path.basename(root)
                        if len(bn) >= 3:   # root name inside a file name -> <root> (whole tokens only)
                            g = re.sub(r"(?<![A-Za-z0-9])" + re.escape(bn) + r"(?![A-Za-z0-9])", "<root>", g)
                        pat = os.path.normpath(os.path.join(rel, g))
                        if pat not in seen:
                            seen.add(pat); cnt[pat] += 1; ex.setdefault(pat, os.path.join(dp, f))
            for pat, c in cnt.items():
                if c / len(pick) < 0.3 or len(pick) < 3:
                    continue
                if any(fnmatch.fnmatchcase(pat, g) for g in spec_globs.get(scope, [])):
                    continue
                if re.search(r"\.(png|pdf|html|log|bak)$|/heatmaps/|_Log\.(progress\.)?out$|SJ\.out\.tab$|\.idx$|removal_summary|\.lock$", pat):
                    continue
                out.append((scope, m, pat, c, len(pick), ex[pat]))
    return out


def main():
    if not BD or not os.path.isdir(BD):
        if not QUIET:
            print("products_build: [hivemind].products_root is not set (or missing); nothing to do")
        return
    if not os.path.exists(SPEC):
        if not QUIET:
            print(f"products_build: no spec file {SPEC}; nothing to do")
        return
    os.makedirs(C.HIVEMIND_DIR, exist_ok=True)
    t0 = time.time()
    R = roots()
    spec = read_spec()
    rows, need_r = [], []
    spec_globs = collections.defaultdict(list)
    for s in spec:
        variants = braces(s["pattern"])
        if s["scope"] != "abs":
            spec_globs[s["scope"]] += [to_glob(v) for v in variants]
        cov_parts, examples = [], []
        for v in variants:
            gl = to_glob(v)
            if s["scope"] == "abs":
                hits = sorted(glob.glob(gl), key=lambda p: -os.path.getmtime(p))
                if hits:
                    cov_parts.append(f"{len(hits)} file(s)" + (f" for {v}" if len(variants) > 1 else ""))
                    examples += hits[:2]
                continue
            per = collections.OrderedDict()
            for m, root in R.get(s["scope"], []):
                tot, have = per.get(m, (0, 0))
                hit = matches(root, v, cap=2)
                per[m] = (tot + 1, have + bool(hit))
                if hit and len(examples) < 2 and not any(e.startswith(root + "/") for e in examples):
                    examples += hit[:1]
            have_any = sum(h for _, h in per.values())
            if have_any:
                lab = re.sub(r"^\{?,?", "", v) if len(variants) > 1 else ""
                cov_parts.append((f"[{v}] " if len(variants) > 1 else "") + ", ".join(f"{m} {h}/{t}" for m, (t, h) in per.items() if h))
        hdrs = []
        for e in examples[:2]:
            h = text_header(e)
            if h is None and size_ok(e):
                need_r.append(e)
            hdrs.append(h)
        rows.append(dict(s, variants=variants, coverage="; ".join(cov_parts) or "none found", examples=examples[:2], hdrs=hdrs, status="documented"))
    for scope, m, pat, c, n, ex in discover(R, spec_globs):
        h = text_header(ex)
        if h is None and size_ok(ex):
            need_r.append(ex)
        rows.append(dict(scope=scope, pattern=pat, title=f"(undocumented) {os.path.basename(pat)} in {scope} folders", contains="Auto-discovered file pattern; no spec row yet (add one to products_spec.tsv).",
                         key="", producer="", tags="", variants=[pat], coverage=f"sample: {m} {c}/{n}", examples=[ex], hdrs=[h], status="auto"))
    rh = r_headers(sorted(set(need_r)))
    today = dt.date.today().isoformat()
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# hivemind data-products catalog, generated by products_build.py from products_spec.tsv on " + today +
                ". One row per product type. Do not edit: edit products_spec.tsv.\n")
        f.write("\t".join(["id", "scope", "pattern", "title", "contains", "columns", "key", "producer", "coverage", "example", "tags", "status", "updated"]) + "\n")
        for i, r in enumerate(rows, 1):
            cols = ""
            for e, h in zip(r["examples"], r["hdrs"]):
                h = h if h is not None else rh.get(e, "")
                if h:
                    cols = h; break
            ex = r["examples"][0] if r["examples"] else ""
            vals = [f"P{i:03d}", r["scope"], r["pattern"], r["title"], r["contains"], cols, r["key"], r["producer"], r["coverage"], ex, r["tags"], r["status"], today]
            f.write("\t".join(str(v).replace("\t", " ").replace("\n", " ") for v in vals) + "\n")
    os.replace(tmp, OUT)
    if not QUIET:
        nd = sum(r["status"] == "documented" for r in rows)
        print(f"products.tsv: {len(rows)} rows ({nd} documented, {len(rows)-nd} auto) in {time.time()-t0:.0f}s; R probed {len(set(need_r))} files")


if __name__ == "__main__":
    main()
