#!/usr/bin/env python3
"""hivemind personal indices (2026-11-26). Zero LLM tokens. Usually called through `hm index ...`:
  hm index add <agent> <path> [kind] [--depth N]   append a folder/file to indices/<agent>/sources.tsv
                                                   kind: auto (default) | task | doc | script | fig | data (row kind of the top row)
  hm index build <agent>                           (re)build indices/<agent>/catalog.sqlite with the hm_build.py extractors
  hm index list                                    indices, sources, rows, build time
  hm index rm <agent> <path>                       remove a source line (rebuild afterwards)
  hm_index.py refresh [--quiet]                    rebuild every index whose sources changed (used by the hivemind-personal job)
Layout: HIVEMIND_DIR/indices/<agent>/{sources.tsv, catalog.sqlite, notes.tsv, tags.tsv, synonyms.tsv}. Writes only inside
indices/<agent>/; the master catalog (HIVEMIND_DIR/catalog.sqlite) is never touched. If HM_AGENT is set, only that agent's
index is writable.
Paths under the shared root ([hivemind].shared_root, or the first [paths].mount_aliases group) are stored as
@shared/<relative path>, so the same index works in every container that mounts the shared directory at another prefix.
"""
import os, re, sys, time, sqlite3, fcntl, importlib.util, datetime as dt
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
IDX = os.path.join(C.HIVEMIND_DIR, "indices")
HOME = os.path.expanduser("~")
TOK = "@shared"


def _shared_prefixes():
    """Every spelling of the shared root (configured root + its mount aliases); the local one is the first that exists."""
    if C.HM_SHARED_ROOT:
        cand = [C.HM_SHARED_ROOT.rstrip("/")] + [p.rstrip("/") for p in C.alt_mount_paths(C.HM_SHARED_ROOT.rstrip("/") + "/.")]
        cand = [p[:-2] if p.endswith("/.") else p for p in cand]
    elif C.MOUNT_ALIASES:
        cand = [p.rstrip("/") for p in C.MOUNT_ALIASES[0]]
    else:
        return "", []
    cand = list(dict.fromkeys(p for p in cand if p))
    here = next((p for p in cand if os.path.isdir(p)), cand[0])
    return here, sorted(set(cand), key=len, reverse=True)


OW, OW_PREFIXES = _shared_prefixes()                  # shared root as seen by this caller, all its spellings
NAME_OK = re.compile(r"^[a-z0-9][a-z0-9._-]{1,40}$")
MASTER = C.COORDINATOR

_spec = importlib.util.spec_from_file_location("hm_build", os.environ.get("HM_BUILDER", f"{HERE}/hm_build.py"))
B = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(B)


# ---------------- paths valid in every container ----------------
def canon(p):
    """Absolute local path -> @shared/<rel> when inside the shared root, else the absolute path."""
    for pre in OW_PREFIXES:
        if p == pre or p.startswith(pre + "/"):
            return TOK + p[len(pre):]
    return p


def local(p):
    """@shared/<rel> (or another container's spelling of the shared root) -> path valid for this caller."""
    if p.startswith(TOK):
        return OW + p[len(TOK):]
    for pre in OW_PREFIXES:
        if p.startswith(pre + "/") and not os.path.exists(pre):
            return OW + p[len(pre):]
    return p


def show(p):
    """Display form for the caller: shared-root paths rewritten to the prefix that exists here, home as ~/."""
    q = p
    if q.startswith(TOK):
        q = OW + q[len(TOK):]
    else:
        for pre in OW_PREFIXES:
            if pre != OW and q.startswith(pre + "/") and not os.path.exists(pre):
                q = OW + q[len(pre):]
                break
    return q.replace(HOME + "/", "~/")


def idir(agent):
    return os.path.join(IDX, agent)


def check_agent(agent, write=True):
    if not NAME_OK.match(agent or "") or agent in ("master", "indices"):
        sys.exit(f"bad agent name {agent!r} (lowercase letters, digits, . _ -)")
    me = os.environ.get("HM_AGENT", "")
    if write and me and me != agent and "--force" not in sys.argv:
        sys.exit(f"refused: HM_AGENT={me} may only write indices/{me}/ (peers write only their own index)")


def indices():
    if not os.path.isdir(IDX):
        return []
    return sorted(d for d in os.listdir(IDX) if NAME_OK.match(d) and os.path.isdir(os.path.join(IDX, d)))


def read_sources(agent):
    p = os.path.join(idir(agent), "sources.tsv")
    out = []
    if os.path.exists(p):
        for l in open(p, encoding="utf-8"):
            if l.startswith("#") or not l.strip():
                continue
            x = l.rstrip("\n").split("\t") + ["", "", ""]
            out.append(dict(path=x[0], kind=x[1] or "auto", depth=int(x[2]) if x[2].isdigit() else 4, added=x[3]))
    return out


def atomic_write(p, text):
    tmp = f"{p}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)


# ---------------- add / rm ----------------
def cmd_add(agent, path, kind="auto", depth=4):
    check_agent(agent)
    if kind not in ("auto", "task", "doc", "script", "fig", "data", "figdir"):
        sys.exit("kind must be auto, task, doc, script, fig, figdir or data")
    ap = os.path.abspath(os.path.expanduser(path))
    if not os.path.exists(ap):
        sys.exit(f"no such path: {path}")
    if B.DENY_PATH.search(ap):
        sys.exit("refused: path matches the private/secret exclusion list ([hivemind].exclude_regex)")
    hmd = os.path.abspath(C.HIVEMIND_DIR)
    if ap.startswith(HERE + "/") or ap == HERE or ap.startswith(hmd + "/") or ap == hmd:
        sys.exit("refused: the hivemind folder itself is not a source")
    os.makedirs(idir(agent), exist_ok=True)   # creates HIVEMIND_DIR/indices too
    try:
        os.chmod(IDX, 0o2775); os.chmod(idir(agent), 0o2775)
    except OSError:
        pass
    sp = os.path.join(idir(agent), "sources.tsv")
    c = canon(ap)
    src = read_sources(agent)
    if any(s["path"] == c for s in src):
        print(f"already a source of {agent}: {show(c)}"); return
    old = open(sp, encoding="utf-8").read() if os.path.exists(sp) else \
        f"# hivemind sources of {agent}: path (@shared/ = shared root)<TAB>kind<TAB>depth<TAB>added\n"
    atomic_write(sp, old + f"{c}\t{kind}\t{depth}\t{dt.date.today()}\n")
    print(f"added to indices/{agent}/sources.tsv: {show(c)} ({kind}, depth {depth}); now run: hm index build {agent}")


def cmd_rm(agent, path):
    check_agent(agent)
    sp = os.path.join(idir(agent), "sources.tsv")
    if not os.path.exists(sp):
        sys.exit("no sources.tsv")
    c = canon(os.path.abspath(os.path.expanduser(path)))
    lines = open(sp, encoding="utf-8").read().splitlines()
    keep = [l for l in lines if l.split("\t")[0] not in (c, path)]
    if len(keep) == len(lines):
        sys.exit(f"not a source: {path}")
    atomic_write(sp, "\n".join(keep) + "\n")
    print(f"removed {show(c)}; rebuild with: hm index build {agent}")


# ---------------- build ----------------
def merged_concepts(agent):
    """Shared synonyms.tsv + the agent's own indices/<agent>/synonyms.tsv (personal additions apply only to that agent)."""
    a = B.load_concepts()
    p = os.path.join(idir(agent), "synonyms.tsv") if agent else ""
    if not p or not os.path.exists(p):
        return a
    b = B.load_concepts(p)
    ex = {k: list(v) for k, v in a[0].items()}
    for k, v in b[0].items():
        ex.setdefault(k, []).extend(v)
    p3 = {k: list(v) for k, v in a[1].items()}
    for k, v in b[1].items():
        p3.setdefault(k, []).extend(v)
    rel = dict(a[2])
    for k, v in b[2].items():
        rel[k] = sorted(set(rel.get(k, []) + v))
    return ex, p3, rel


def file_row(e_path, agent, kind):
    name = os.path.basename(e_path)
    st, ext = os.path.splitext(name)
    ext = ext.lower()
    md = B.mdate(os.path.getmtime(e_path))
    if kind in ("auto", "script") and ext in B.SCRIPT_EXT:
        com, outs = B.script_summary(e_path)
        B.add(md, "script", agent, "", name + (": " + com[:140] if com else ""), com + (" OUTPUTS: " + " ".join(outs) if outs else ""), e_path)
    elif kind in ("auto", "fig") and ext in B.FIG_EXT:
        B.add(B.name_date(st) or md, "fig", agent, "", st, f"in {os.path.basename(os.path.dirname(e_path))}", e_path)
    elif kind == "data" or (kind == "auto" and ext in B.DATA_EXT):
        B.add(B.name_date(name) or md, "data", agent, "1 file", name, f"data file {name}", e_path)
    else:
        txt = B.head(e_path, 3000) if ext in B.TEXT_EXT or ext in B.SCRIPT_EXT or ext == "" else ""
        B.add(B.name_date(name) or md, "doc" if kind == "auto" else kind, agent, "", f"{name}: {B.title_of(txt, name)}", txt[:500], e_path)


def dir_row(d, agent, kind):
    try:
        ents = [e for e in os.scandir(d) if e.is_file(follow_symlinks=False) and not B.DENY_PATH.search(e.name)]
    except OSError:
        return
    names = {e.name: e for e in ents}
    rep = next((r for r in B.REPORT_NAMES if r in names), None)
    txt = B.head(names[rep].path) if rep else ""
    mt = max([e.stat().st_mtime for e in ents] or [os.path.getmtime(d)])
    k = kind if kind != "auto" else ("task" if rep else "figdir")
    B.add(B.name_date(os.path.basename(d)) or B.mdate(mt), k, agent, "report" if rep else "dir",
          f"{os.path.basename(d)}: {B.title_of(txt, os.path.basename(d))}" if rep else os.path.basename(d),
          txt[:800] + " FILES: " + " ".join(sorted(names)[:60]), d)


def write_catalog(db, items, cmap, ctags):
    """Same schema as hm_build.py (items + fts + meta), so hm ranks master and personal rows with one formula."""
    tmp = f"{db}.tmp{os.getpid()}"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    con.execute("create table items(id integer primary key, date text, kind text, agent text, status text, title text, body text, path text, tp text, tb text)")
    con.execute("create virtual table fts using fts5(title, ptok, body, tokenize='porter unicode61', content='')")
    for i, it in enumerate(items, 1):
        p0 = it["path"].split("  ")[0]
        lp = local(p0)
        kw = " ".join(k for tp_, k in ctags if lp == tp_ or lp.startswith(tp_ + ":") or (tp_.endswith("/**") and lp.startswith(tp_[:-2])))
        ttl = B.toks(it["title"] + " " + kw)
        ptk = B.toks((lp.replace(OW, os.path.basename(OW)) if OW else lp) + " " + it["kind"] + " " + it["agent"] + " " + (it["date"] or ""))
        ct_t = B.concept_tags(it["title"] + " " + kw + " " + os.path.basename(p0), cmap)
        ct_b = [t for t in B.concept_tags(it["body"], cmap) if t not in ct_t]
        bt = B.toks(it["body"])
        con.execute("insert into items values(?,?,?,?,?,?,?,?,?,?)", (i, it["date"], it["kind"], it["agent"], it["status"], it["title"], it["body"],
                    it["path"], ttl + " " + ptk + " " + " ".join(ct_t) + (" qqcurated" if kw else ""), bt + " " + " ".join(ct_b)))
        con.execute("insert into fts(rowid,title,ptok,body) values(?,?,?,?)", (i, ttl + " " + " ".join(ct_t), ptk, bt + " " + " ".join(ct_b)))
    con.execute("create table meta(k text primary key, v text)")
    con.execute("insert into meta values('built', ?)", (dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),))
    con.commit(); con.close()
    os.replace(tmp, db)


def cmd_build(agent, quiet=False):
    check_agent(agent)
    d = idir(agent)
    if not os.path.isdir(d):
        sys.exit(f"no index {agent}; start with: hm index add {agent} <path>")
    t0 = time.time()
    lock = open(os.path.join(d, ".build.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"{agent}: another build is running", file=sys.stderr); return
    B.ITEMS.clear()
    for s in read_sources(agent):
        p = local(s["path"])
        if not os.path.exists(p):
            if not quiet:
                print(f"  skip (not visible in this container): {show(s['path'])}", file=sys.stderr)
            continue
        if os.path.isdir(p):
            dir_row(p, agent, s["kind"])
            B.crawl(p, s["depth"], agent)
        else:
            file_row(p, agent, s["kind"])
    np_ = os.path.join(d, "notes.tsv")
    if os.path.exists(np_):
        for l in open(np_, encoding="utf-8"):
            x = l.rstrip("\n").split("\t")
            if len(x) >= 3:
                B.add(x[0], "note", agent, "curated", x[1], x[1], x[2])
    seen, items = set(), []
    for it in B.ITEMS:
        it["path"] = canon(it["path"]) if not it["path"].startswith(TOK) else it["path"]
        k = (it["kind"], it["path"], it["title"])
        if k not in seen:
            seen.add(k); items.append(it)
    ctags = B.load_tags() + (B.load_tags(os.path.join(d, "tags.tsv")) if os.path.exists(os.path.join(d, "tags.tsv")) else [])
    ctags = [(local(canon(p)), k) for p, k in ctags]
    write_catalog(os.path.join(d, "catalog.sqlite"), items, merged_concepts(agent), ctags)
    try:
        os.chmod(os.path.join(d, "catalog.sqlite"), 0o664)
    except OSError:
        pass
    if not quiet:
        print(f"index {agent}: {len(items)} rows in {time.time() - t0:.1f}s -> {show(os.path.join(d, 'catalog.sqlite'))}")


# ---------------- refresh (job) ----------------
def newer_than(p, t, depth):
    """True if p or anything below it (crawl pruning rules, up to depth) has mtime > t."""
    try:
        if os.path.getmtime(p) > t:
            return True
    except OSError:
        return False
    if not os.path.isdir(p):
        return False
    stack = [(p, 0)]
    while stack:
        d, k = stack.pop()
        try:
            for e in os.scandir(d):
                if e.is_dir(follow_symlinks=False):
                    if e.name in B.PRUNE_DIR or e.name.startswith("."):
                        continue
                    if e.stat(follow_symlinks=False).st_mtime > t:
                        return True
                    if k < depth:
                        stack.append((e.path, k + 1))
                elif e.is_file(follow_symlinks=False) and e.stat(follow_symlinks=False).st_mtime > t:
                    return True
        except OSError:
            continue
    return False


def cmd_refresh(quiet=False):
    shared = [C.hm_data(f) for f in ("synonyms.tsv", "tags.tsv")] + [os.path.join(HERE, f) for f in ("hm_build.py", "hm_index.py")]
    for a in indices():
        d = idir(a)
        db = os.path.join(d, "catalog.sqlite")
        if not os.path.exists(os.path.join(d, "sources.tsv")) and not os.path.exists(os.path.join(d, "notes.tsv")):
            continue
        t = os.path.getmtime(db) if os.path.exists(db) else 0
        own = [os.path.join(d, f) for f in ("sources.tsv", "notes.tsv", "tags.tsv", "synonyms.tsv")]
        stale = any(os.path.exists(f) and os.path.getmtime(f) > t for f in own + shared) or \
            any(newer_than(local(s["path"]), t, s["depth"]) for s in read_sources(a))
        if stale:
            os.environ.pop("HM_AGENT", None)
            try:
                cmd_build(a, quiet)
            except SystemExit as e:
                print(f"index {a}: {e}", file=sys.stderr)
            except Exception as e:  # one broken index must not stop the others
                print(f"index {a} failed: {e}", file=sys.stderr)


def cmd_list():
    for a in indices():
        d = idir(a)
        db = os.path.join(d, "catalog.sqlite")
        n, built = 0, "never"
        if os.path.exists(db):
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                n = con.execute("select count(*) from items").fetchone()[0]
                built = con.execute("select v from meta where k='built'").fetchone()[0]
            except sqlite3.Error:
                pass
        print(f"{a}: {n} rows, built {built}")
        for s in read_sources(a):
            print(f"    {show(s['path'])}  ({s['kind']}, depth {s['depth']}, added {s['added']})")


def main(argv):
    quiet = "--quiet" in argv
    depth = 4
    if "--depth" in argv:
        i = argv.index("--depth"); depth = int(argv[i + 1]); del argv[i:i + 2]
    args = [x for x in argv if x not in ("--quiet", "--force")]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__); return
    c = args[0]
    if c == "add" and len(args) in (3, 4):
        cmd_add(args[1], args[2], args[3] if len(args) == 4 else "auto", depth)
    elif c == "build" and len(args) == 2:
        cmd_build(args[1], quiet)
    elif c == "rm" and len(args) == 3:
        cmd_rm(args[1], args[2])
    elif c == "refresh":
        cmd_refresh(quiet)
    elif c == "list":
        cmd_list()
    else:
        print(__doc__); sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
