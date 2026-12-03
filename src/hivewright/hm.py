#!/usr/bin/env python3
"""hm - query the hivemind catalog. Zero LLM tokens to run; ~40 tokens per result line.
  hm "retry queue timeout"                 top 10 (date kind agent | title | path)
  hm -n 5 -k fig,legend "fig 6"            limit / restrict kinds (task figdir fig script doc legend commit board drive plan memory ask note)
  hm -a worker "retry"                     restrict producer agent
  hm --since 2d [query]                    recent items only (Nd / YYYY-MM-DD); without query = digest of what was produced
  hm -v ...                                also print the body snippet
  hm note "text with keywords" /path       add a curated pointer (stored in notes.tsv; indexed at next build)
  hm syn                                   list concepts; hm syn <word> = which concept; hm syn <concept> "term, term" [related] = add
  hm --build [--drive]                     rebuild now (master)
All data lives in HIVEMIND_DIR (env HM_HOME; [paths].hivemind_dir); sources are configured under [hivemind].
Personal indices (indices/<agent>/; peers write only their own; master catalog untouched):
  hm --mine "words"  (or HM_AGENT=<you>)   master + your index, rows labelled [index]
  hm --index <agent> "words"               only that index;   hm --all "words"  master + every personal index
  hm index add <you> <path> [kind]          add a folder/file to your sources.tsv;  hm index build <you>;  hm index list
  hm note --mine "text" /path              note into your index (default when HM_AGENT is a peer);  hm syn --mine ... likewise
Concept map: synonyms.tsv (query words expand to their concept, e.g. "crash" also finds traceback / segfault / exit code);
curated keywords per path: tags.tsv (both fall back to the generic examples in data/ until you create your own).
Kinds also: product (stored data products: products.tsv, e.g. -k product "results table"), func (R functions of the
configured func_roots), data (result-table folders).
"""
import os, re, sys, sqlite3, argparse, datetime as dt, importlib.util
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
if sys.argv[1:2] == ["index"]:      # personal indices: hm index add|build|list|rm (hm_index.py)
    os.execv(sys.executable, [sys.executable, f"{HERE}/hm_index.py"] + sys.argv[2:])
spec = importlib.util.spec_from_file_location("hm_index", f"{HERE}/hm_index.py")
I = importlib.util.module_from_spec(spec); spec.loader.exec_module(I)
B = I.B
# ranking: paths of the configured git repos (or [hivemind].prefer_paths) +1, demote_path_regex -1
PREFER = [os.path.expanduser(p) for p in (C.HM_PREFER_PATHS if C.HM_PREFER_PATHS is not None else [r["path"] for r in C.HM_GIT_REPOS])]
DEMOTE = re.compile(C.HM_DEMOTE_RE) if C.HM_DEMOTE_RE else None
preferred = lambda p: any(x and x in p for x in PREFER)
INTENT = False   # v3: query asks for a stored/existing product
CMAP = None   # concept map used by qterms (shared synonyms.tsv, plus the personal one of the querying agent)

SYN = [{"fig", "figure", "figs", "figures"}, {"supp", "supplementary", "sup", "suppl", "suppfig"}, {"ortholog", "orthologue", "orthologs", "orthologous"},
       {"plot", "plots"}, {"tree", "cladogram", "phylogeny"}, {"icon", "icons", "silhouette", "phylopic"}, {"baseline", "original"},
       {"drive", "gdrive"}, {"human", "hsapiens", "homo"}, {"mouse", "mmusculus", "mus"}, {"style", "styled", "restyle", "redesign"},
       {"index", "indices", "indexes"}, {"matrix", "matrices"}, {"analysis", "analyses"}, {"percent", "pct", "percentage"}]
# v3 (2026-11-26): a query asking for something that already exists ranks stored data products (kind product) first
STORED_INTENT = {"stored", "store", "existing", "exist", "exists", "precomputed", "already", "saved", "cached", "cache", "table", "tables",
                 "product", "products", "where"}
STOP = set("the a an of with and for to in on at is was we did that this it from by our my i you what where which find show plot".split()) - {"plot"}
KIND_BONUS = {"product": 1.0, "func": 0.8, "data": 0.6, "legend": 2.0, "note": 2.0, "task": 1.5, "figdir": 1.2, "script": 1.0, "memory": 1.5, "drive": 0.9, "fig": 0.8, "doc": 0.7,
              "plan": 0.5, "commit": 0.4, "board": 0.2, "ask": 0.0}


def qterms(q):
    q = re.sub(r"\b(?:fig(?:ure)?|supp(?:lementary)?(?:\s+fig(?:ure)?)?)\.?\s*(\d+)([a-z])?\b",
               lambda m: m.group(0) + " ", q, flags=re.I)
    ts = [t for t in B.toks(q).split() if t not in STOP]
    # "nov 12" -> nov12 is added by toks(); drop the bare month and day so they do not dilute coverage
    al = [t for t in ts if re.fullmatch(r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\d{1,2}", t)]
    if al:
        drop = set()
        for a in al:
            drop |= {a[:3], a[3:]}
        ts = [t for t in ts if t not in drop]
    if any(re.fullmatch(r"(supp)?figid\d+[a-z]?", t) for t in ts):
        ts = [t for t in ts if not re.fullmatch(r"(supp|sup|suppl|supplementary)?(fig|figure|figs|figures)?\d*|s|[a-z]|\d+[a-z]|(supp)?figid\d+[a-z]", t)
              or re.fullmatch(r"(supp)?figid\d+", t)]
    # concept map: phrases/words of the query that are concept terms become one group {word: 1.0, qq<concept>: 0.85, related: 0.5}
    cmap = CMAP or B.load_concepts()
    words = [w for w in B.norm_words(q) if w not in STOP]
    spans = sorted(B.concept_spans(words, cmap), key=lambda x: (x[0] - x[1], x[0]))
    taken, cgroups, inspan = set(), [], {}
    for a_, b_, c in spans:
        rng = set(range(a_, b_))
        key = (a_, b_)
        if key in inspan:                       # same span, another concept
            inspan[key][f"qq{c}"] = 1.0 if b_ - a_ > 1 else 0.85
            continue
        if rng & taken:
            continue
        taken |= rng
        g = {f"qq{c}": 1.0 if b_ - a_ > 1 else 0.85}
        inspan[key] = g; cgroups.append((key, g))
    for key, g in cgroups:
        for c in [k[2:] for k in list(g)]:
            for r in cmap[2].get(c, []):
                g.setdefault(f"qq{r}", 0.5)
    spanword = {words[i] for (a_, b_), g in cgroups for i in range(a_, b_)}
    groups = []
    for (a_, b_), g in cgroups:
        if b_ - a_ == 1:
            for t in B.toks(words[a_]).split():
                if t in ts:
                    g[t] = 1.0
        groups.append(g)
    for t in ts:
        if t in spanword or any(t in g for g in groups):
            continue
        g = {x: 1.0 for x in next((s for s in SYN if t in s), {t})}
        if g not in groups:
            groups.append(g)
    return groups


def syn(args, p=None):
    """p = personal synonyms.tsv of the querying agent: listed/looked up together with the shared file; additions go there."""
    lines = []
    shared = C.hm_seed("synonyms.tsv")       # HIVEMIND_DIR/synonyms.tsv, else the shipped example
    for f in ([shared] if os.path.exists(shared) else []) + ([p] if p and os.path.exists(p) else []):
        lines += [l.rstrip("\n").split("\t") for l in open(f, encoding="utf-8") if l.strip() and not l.startswith("#")]
    if not args:
        for x in lines:
            print(f"{x[0]:<12} {x[1][:150]}")
        return
    if len(args) == 1:
        cm = CMAP or B.load_concepts()
        cs = sorted({c for _, _, c in B.concept_spans(B.norm_words(args[0]), cm)})
        for x in lines:
            if re.sub(r"[^a-z0-9]", "", x[0].lower()) in cs or x[0] == args[0]:
                print(f"{x[0]}: {x[1]}" + (f"  (related: {x[2]})" if len(x) > 2 and x[2] else ""))
        if not cs:
            print("no concept; add one with: hm syn <concept> \"term, term\" [related]")
        return
    c, terms, rel = args[0], args[1], (args[2] if len(args) > 2 else "")
    if "\t" in terms + rel or B.DENY_TEXT.search(terms):
        sys.exit("refused")
    if not p:                                 # shared file: start from the example so its concepts are kept
        p = C.hm_data("synonyms.tsv")
        if not os.path.exists(p):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w", encoding="utf-8").write(open(shared, encoding="utf-8").read() if os.path.exists(shared) else
                                                 "# concept<TAB>terms (comma separated, * = prefix)<TAB>related concepts\n")
    elif not os.path.exists(p):
        open(p, "w", encoding="utf-8").write("# personal concept additions (same format as the shared synonyms.tsv)\n")
    txt = open(p, encoding="utf-8").read().splitlines()
    for i, l in enumerate(txt):
        x = l.split("\t")
        if not l.startswith("#") and x[0] == c:
            x[1] = x[1] + ", " + terms
            if rel:
                x = x + [""] if len(x) < 3 else x
                x[2] = ",".join(filter(None, [x[2], rel]))
            txt[i] = "\t".join(x)
            break
    else:
        txt.append("\t".join([c, terms] + ([rel] if rel else [])))
    tmp = p + ".tmp"
    open(tmp, "w", encoding="utf-8").write("\n".join(txt) + "\n")
    os.replace(tmp, p)
    print(f"concept {c} updated in {I.show(p)} (queries now; index tags at next build)")


def open_db(p):
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True)


def score_db(con, groups, filt, master):
    """Candidates of one catalog, scored with the common formula -> [(score, row)]."""
    expr = " OR ".join('"%s"' % t + (" OR %s*" % t if len(t) >= 4 and t.isalpha() and t.isascii() and not t.startswith("qq") else "")
                       for g in groups for t in g)
    try:
        cand = con.execute("select i.id,i.date,i.kind,i.agent,i.status,i.title,i.path,i.body, bm25(fts, 6.0, 4.0, 1.0), "
                           "i.tp, i.tb from fts join items i on i.id=fts.rowid where fts match ? order by 9 limit 3000", (expr,)).fetchall()
    except sqlite3.OperationalError as e:   # catalog of an older builder (no tp/tb columns): rebuild with hm --build
        print(f"# catalog unreadable ({e}); rebuild with: hm --build", file=sys.stderr)
        return []
    seen_ids = {r[0] for r in cand}   # v3: the ~100 product rows are always candidates (a broad query can push them past the bm25 limit)
    try:
        cand += [r for r in con.execute("select i.id,i.date,i.kind,i.agent,i.status,i.title,i.path,i.body, 0.0, i.tp, i.tb from items i "
                                        "where i.kind='product'").fetchall() if r[0] not in seen_ids]
    except sqlite3.OperationalError:
        pass
    today = dt.date.today()
    scored = []
    for r in cand:
        if not filt(r):
            continue
        tp = set(r[9].split())
        tb = set(r[10].split())

        def hit(g, pool):
            return max((w for t, w in g.items() if t in pool or (len(t) >= 4 and t.isalpha() and not t.startswith("qq")
                                                                  and any(x.startswith(t) for x in pool))), default=0.0)
        wt = [2.0 if any(re.fullmatch(r"(supp)?figid\d+|[a-z]{3}\d{1,2}|20\d{6}", t) for t in g) else 1.0 for g in groups]  # ids and dates count double
        cov = sum(w * max(hit(g, tp), 0.6 * hit(g, tb)) for g, w in zip(groups, wt)) / sum(wt)
        try:
            age = (today - dt.date.fromisoformat(r[1][:10])).days
        except Exception:
            age = 365
        s = 14 * cov + min(-r[8], 30) / 30 * 3 + KIND_BONUS.get(r[2], 0) + max(0, 1 - age / 60)
        s += 1.5 if "qqcurated" in tp else 0   # tags.tsv entry = curated important artifact
        if r[2] == "product" and not (r[4] or "").endswith("-auto"):
            s += 5.0 if INTENT else 0.5   # v3: stored data products; strongest when the query asks for an existing table/file
        s += -1.0 if DEMOTE and DEMOTE.search(r[6]) else (1.0 if preferred(r[6]) else 0)
        scored.append((s, r))
    return scored


def main():
    global CMAP
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("q", nargs="*"); ap.add_argument("-n", type=int, default=10); ap.add_argument("-k", default="")
    ap.add_argument("-a", default=""); ap.add_argument("--since", default=""); ap.add_argument("-v", action="store_true")
    ap.add_argument("--build", action="store_true"); ap.add_argument("--drive", action="store_true"); ap.add_argument("-h", "--help", action="store_true")
    ap.add_argument("--mine", action="store_true"); ap.add_argument("--index", default=""); ap.add_argument("--all", action="store_true")
    ap.add_argument("--agent", default=os.environ.get("HM_AGENT", ""))
    a = ap.parse_intermixed_args()   # options may follow positionals (hm note --mine "text" /path)
    if a.help or (not a.q and not a.since and not a.build):
        print(__doc__); return
    if a.build:
        os.execvp("nice", ["nice", "-n", "19", sys.executable, f"{HERE}/hm_build.py"] + (["--drive"] if a.drive else []))
    me = a.agent
    if a.mine and not me:
        sys.exit("--mine needs your agent name: HM_AGENT=<you> hm --mine ... (or --agent <you>)")
    personal = bool(a.mine or (me and me != I.MASTER))   # peers' notes/synonyms go to indices/<me>/, never to the master files
    if a.q and a.q[0] == "note":
        if len(a.q) < 3:
            sys.exit('usage: hm note [--mine] "text" /path')
        if B.DENY_TEXT.search(a.q[1]) or B.DENY_PATH.search(a.q[2]):
            sys.exit("refused: matches the private/secret exclusion list")
        if personal:
            I.check_agent(me)
            os.makedirs(I.idir(me), exist_ok=True)
            pth = I.canon(os.path.abspath(os.path.expanduser(a.q[2]))) if a.q[2].startswith(("/", "~")) else a.q[2]
            with open(os.path.join(I.idir(me), "notes.tsv"), "a") as f:
                f.write(f"{dt.date.today()}\t{a.q[1]}\t{pth}\n")
            print(f"noted in indices/{me}/notes.tsv (indexed at next refresh, or now: hm index build {me})"); return
        os.makedirs(C.HIVEMIND_DIR, exist_ok=True)
        with open(C.hm_data("notes.tsv"), "a") as f:
            f.write(f"{dt.date.today()}\t{a.q[1]}\t{a.q[2]}\n")
        print("noted (indexed at next build)"); return
    # which catalogs: master (default), + own index (--mine / HM_AGENT), only one (--index), all (--all)
    pidx = lambda x: os.path.join(I.idir(x), "catalog.sqlite")
    if a.index:
        I.check_agent(a.index, write=False)
        if not os.path.exists(pidx(a.index)):
            sys.exit(f"no catalog for index {a.index}; existing: {', '.join(I.indices()) or 'none'}")
        dbs = [(a.index, pidx(a.index))]
        synagent = a.index
    else:
        dbs = [("master", B.DB)]
        if a.all:
            dbs += [(x, pidx(x)) for x in I.indices() if os.path.exists(pidx(x))]
        elif me and os.path.exists(pidx(me)):
            dbs.append((me, pidx(me)))
        synagent = me
    if synagent:
        CMAP = I.merged_concepts(synagent)
    if a.q and a.q[0] == "syn":
        if personal or a.index:
            ag = a.index or me
            if len(a.q) > 2:
                I.check_agent(ag)
                os.makedirs(I.idir(ag), exist_ok=True)
            return syn(a.q[1:], os.path.join(I.idir(ag), "synonyms.tsv"))
        return syn(a.q[1:])
    multi = len(dbs) > 1 or dbs[0][0] != "master"
    since = ""
    if a.since:
        m = re.fullmatch(r"(\d+)d", a.since)
        since = (dt.date.today() - dt.timedelta(days=int(m.group(1)))).isoformat() if m else a.since
    kinds = [k for k in a.k.split(",") if k]
    filt = lambda r: (not since or (r[1] or "") >= since) and (not kinds or r[2] in kinds) and (not a.a or a.a in r[3])
    cons, builts = [], []
    for lab, p in dbs:
        try:
            c = open_db(p)
            builts.append((lab, c.execute("select v from meta where k='built'").fetchone()[0]))
            cons.append((lab, c))
        except sqlite3.Error as e:
            print(f"# index {lab} unreadable ({e}); skipped", file=sys.stderr)
    if not a.q:  # digest: newest first, compact kinds only
        rows = []
        for lab, con in cons:
            rows += [(r, lab) for r in con.execute("select id,date,kind,agent,status,title,path,body from items") if filt(r)]
        rows.sort(key=lambda x: (x[0][1] or ""), reverse=True)
        rows = [x for x in rows if kinds or x[0][2] in ("task", "figdir", "legend", "commit", "note", "drive")]
        out = rows[: a.n]
    else:
        groups = qterms(" ".join(a.q))
        global INTENT
        INTENT = bool(STORED_INTENT & set(re.findall(r"[a-z]+", " ".join(a.q).lower())))
        if not groups:
            sys.exit("empty query")
        scored = []
        for lab, con in cons:
            scored += [(s, r, lab) for s, r in score_db(con, groups, filt, lab == "master" and len(cons) == 1)]
        scored.sort(key=lambda x: -x[0])
        out, perdir, titles = [], {}, {}
        for s, r, lab in scored[:400]:
            tk = re.sub(r"^[^:]*: ", "", r[5])[:80] if r[2] in ("script", "doc", "task") else r[2] + r[5]
            if tk in titles:      # same script/report copied to several places: one row; the preferred repo copy unless the other copy is newer
                j = titles[tk]
                if j < len(out) and preferred(r[6]) and not preferred(out[j][0][6]) and (r[1] or "") >= (out[j][0][1] or ""):
                    out[j] = (r, lab)
                continue
            titles[tk] = len(out)  # at most 2 rows per directory so one folder cannot flood the answer
            d = os.path.dirname(r[6].split("  ")[0]) if r[2] in ("fig", "script", "doc") else r[6].split("  ")[0].split(":")[0]
            if re.search(r"/20\d{6}T\d{4,6}Z?$", d):   # timestamped run folders (periodic worker reports): 2 per parent
                d = os.path.dirname(d)
            if multi:
                d = I.canon(I.local(d))   # same folder in master (absolute) and personal (@shared/) indices
            perdir[d] = perdir.get(d, 0) + 1
            if r[2] == "product" and not INTENT:   # v3: without a 'stored/existing/table' query at most 3 product rows
                nprod = sum(1 for x, _ in out if x[2] == "product")
                if nprod >= 3:
                    continue
            if perdir[d] <= 2 and len(out) < a.n:
                out.append((r, lab))
    for r, lab in out[: a.n if a.q else len(out)]:
        st = f" ({r[4]})" if r[4] else ""
        li = f"[{lab}] " if multi else ""
        print(f"{r[1]} {r[2]:<6} {li}{r[3]}{st} | {r[5][:120]} | {I.show(r[6])}")
        if a.v:
            print("    " + r[7][:300])
    if multi:
        print("# built " + "; ".join(f"{l} {b}" for l, b in builts) + "; -v for snippets, -k/-a/--since to filter")
    else:
        print(f"# catalog built {builts[0][1] if builts else '?'}; -v for snippets, -k/-a/--since to filter")


if __name__ == "__main__":
    main()
