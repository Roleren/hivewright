#!/usr/bin/env python3
"""hivemind catalog builder (zero LLM tokens). One row per artifact: date, kind, agent, status, title, path.
Usage: hm_build.py [--drive] [--quiet] [--timing]   (--drive also runs [hivemind].drive_cmd, which refreshes drive.tsv)
Sources come from the [hivemind] config section (sources, git_repos, func_roots, board_files, memory_dir,
transcripts_dir); products.tsv (stored data products, kind "product") is indexed when present and rebuilt by
products_build.py when it is > 24 h old and [hivemind].products_root is set.
Writes catalog.sqlite (+ catalog.tsv for plain grep) into HIVEMIND_DIR (env HM_HOME); atomic replace.
Reads every source read-only.
"""
import os, re, sys, glob, json, time, sqlite3, subprocess, datetime as dt
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import hw_config as C  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HMD = C.HIVEMIND_DIR                                   # data directory (catalog, notes, synonyms, tags, indices, ...)
DB = os.environ.get("HM_DB", C.hm_data("catalog.sqlite"))
X = lambda p: os.path.expanduser(p) if isinstance(p, str) else p

# (root, max depth, agent label) from [hivemind].sources
ROOTS = [(X(s["path"]), int(s.get("depth", 4)), s.get("agent") or os.path.basename(X(s["path"]).rstrip("/")))
         for s in C.HM_SOURCES]
GIT_REPOS = [dict(r, path=X(r["path"]), worktrees=X(r.get("worktrees", ""))) for r in C.HM_GIT_REPOS]
# Never index: secrets (built in) + the configured exclusions ([hivemind].exclude_regex for paths and file names,
# [hivemind].exclude_text_regex for row titles/bodies, e.g. names of unpublished work).
SECRET_PATH = r"token|secret|credential|passw|oauth|\.ssh|\.env\b|gargle|id_rsa"
DENY_PATH = re.compile("|".join(x for x in (SECRET_PATH, C.EXCLUDE_RE) if x), re.I)
# the eval set must not index itself; personal indices stay out of the master
SKIP_PATH = re.compile(r"(?:/hivemind|" + re.escape(HMD.rstrip("/")) + r")/(eval|plan_versions|indices)(/|$)")
DENY_TEXT = re.compile(C.HM_EXCLUDE_TEXT_RE or r"(?!x)x", re.I)
SECRETLIKE = re.compile(r"(?:sk-|ghp_|xox[bp]-|ya29\.)[\w\-]{10,}|\b(?=[A-Za-z0-9+/]*\d)(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z])[A-Za-z0-9+/]{40,}={0,2}")
PRUNE_DIR = {".git", "__pycache__", "node_modules", "renv", "plotcache", "cache", "libs", "private_R_lib", "private_python",
             "tmp", "temp", "logs", "log", "backups", "state", "work"} | set(C.get("hivemind", "prune_dirs", []))
TEXT_EXT = {".md", ".txt", ".rmd", ".qmd"}
SCRIPT_EXT = {".r", ".py", ".sh"}
DATA_EXT = {".csv", ".tsv", ".fst", ".rds", ".gz", ".parquet", ".json", ".xlsx"} | set(C.get("hivemind", "data_ext", []))
FIG_EXT = {".png", ".pdf", ".svg", ".jpg", ".jpeg", ".pptx", ".html", ".docx"}
REPORT_NAMES = ["REPORT.md", "final.md", "README.md", "HANDOFF.md", "summary.md", "STATUS.md", "BRIEFING.md", "RESULTS.md",
                "NOTES.md", "prompt.md"]
MAX_FILES_PER_DIR = 400      # directories with more entries get a dir row only (data dumps)
MON = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def toks(s):
    """Search tokens: split camelCase / letter-digit boundaries, keep joined words, add date aliases (20261112 -> nov12)."""
    s0 = re.sub(r"[^0-9A-Za-zÀ-ÿ]+", " ", s)
    s1 = re.sub(r"([a-z])([A-Z])", r"\1 \2", s0)
    s1 = re.sub(r"([A-Za-z])(\d)", r"\1 \2", s1)
    s1 = re.sub(r"(\d)([A-Za-z])", r"\1 \2", s1)
    out = (s0 + " " + s1).lower().split()
    for y, m, d in re.findall(r"(20\d\d)[-_]?(0[1-9]|1[0-2])[-_]?([0-3]\d)", s):
        out += [f"{MON[int(m)-1]}{int(d)}", MON[int(m) - 1], f"{y}{m}{d}"]
    for m, d in re.findall(r"\b(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*", s.lower()):
        out.append(f"{d}{int(m)}")
    for d, m in re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b", s.lower()):
        out.append(f"{d}{int(m)}")
    # figure ids: "Supp. Fig. 1", "SuppFig1_full", "SuppS6", "Figure6_splash", "fig6_review", "Fig. 2B" -> suppfigid1 / figid6 / figid2 figid2b
    low = s1.lower()
    for sup, n, pan in re.findall(r"\b(?:(supp|supplementary|suppl|sup)\s+)?(?:fig|figure|figs|figures)\s+(?:s\s*)?(\d{1,2})\b(?:\s+([a-z])\b)?", low):
        out.append(("supp" if sup else "") + "figid" + n)
        if pan:
            out.append(("supp" if sup else "") + "figid" + n + pan)
    for n in re.findall(r"\b(?:supp|supplementary)\s+s\s*(\d{1,2})\b", low):
        out.append("suppfigid" + n)
    seen, res = set(), []
    for t in out:
        if t not in seen:
            seen.add(t); res.append(t)
    return " ".join(res)


# ---------------- concept map (synonyms.tsv) + curated tags (tags.tsv), 2026-11-26 ----------------
def norm_words(s):
    """Word sequence for phrase matching (no dedup, keeps order): split camelCase / letter-digit, lowercase."""
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", s)
    return re.sub(r"[^0-9a-zà-ÿ]+", " ", s.lower()).split()


def load_concepts(path=None):
    """-> (exact: {first word: [(words tuple, concept, last_is_prefix)]}, prefix: [(words, concept)], related: {concept: [concepts]})"""
    path = path or C.hm_seed("synonyms.tsv")
    exact, pref, related = {}, [], {}
    if not os.path.exists(path):
        return exact, {}, related
    for l in open(path, encoding="utf-8"):
        if l.startswith("#") or not l.strip():
            continue
        x = l.rstrip("\n").split("\t")
        c = re.sub(r"[^a-z0-9]", "", x[0].lower())
        related[c] = [re.sub(r"[^a-z0-9]", "", r.lower()) for r in (x[2].split(",") if len(x) > 2 else []) if r.strip()]
        for term in (x[1].split(",") if len(x) > 1 else []):
            term = term.strip()
            if not term:
                continue
            isp = term.endswith("*")
            w = tuple(norm_words(term.rstrip("*")))
            if not w:
                continue
            if isp:
                pref.append((w, c))
            else:
                exact.setdefault(w[0], []).append((w, c))
    p3 = {}
    for w, c in pref:                      # prefix terms indexed by the first 3 letters of their first word
        p3.setdefault(w[0][:3], []).append((w, c))
    return exact, p3, related


def _sing(t):
    return [t] + ([t[:-1]] if len(t) > 3 and t.endswith("s") else []) + ([t[:-2]] if len(t) > 4 and t.endswith("es") else [])


def concept_spans(words, cmap):
    """[(start, end, concept)] for every concept term occurring in the word list."""
    exact, p3 = cmap[0], cmap[1]
    out = []
    n = len(words)
    for i, t in enumerate(words):
        for v in _sing(t):
            for w, c in exact.get(v, ()):
                k = len(w)
                if i + k <= n and all(words[i + j] == w[j] or (j == k - 1 and words[i + j] in _sing_set(w[j])) for j in range(1, k)):
                    out.append((i, i + k, c))
        for w, c in p3.get(t[:3], ()):
            k = len(w)
            if i + k <= n and all(words[i + j] == w[j] for j in range(k - 1)) and words[i + k - 1].startswith(w[-1]):
                out.append((i, i + k, c))
    return out


_SS = {}


def _sing_set(w):
    if w not in _SS:
        _SS[w] = {w, w + "s", w + "es"}
    return _SS[w]


def concept_tags(text, cmap):
    return sorted({"qq" + c for _, _, c in concept_spans(norm_words(text), cmap)})


def load_tags(path=None):
    path = path or C.hm_seed("tags.tsv")
    out = []
    if os.path.exists(path):
        for l in open(path, encoding="utf-8"):
            if l.startswith("#") or "\t" not in l:
                continue
            p, kw = l.rstrip("\n").split("\t", 1)
            out.append((os.path.expanduser(p).rstrip("/"), kw))
    return out


def clean(s, n=600):
    s = SECRETLIKE.sub("[redacted]", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n]


def head(path, n=6000):
    try:
        with open(path, "rb") as f:
            return f.read(n).decode("utf-8", "replace")
    except OSError:
        return ""


def title_of(text, fallback):
    for line in text.splitlines():
        l = line.strip().lstrip("#").strip().strip("*").strip()
        if len(l) > 3 and not l.startswith(("---", "```", "<!--")):
            return clean(l, 160)
    return fallback


def name_date(s):
    m = re.findall(r"(20\d\d)[-_]?(0[1-9]|1[0-2])[-_]?([0-3]\d)", s)
    if m:
        y, mo, d = m[-1]
        return f"{y}-{mo}-{d}"
    return None


def mdate(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")


ITEMS = []  # dict(date, kind, agent, status, title, body, path)


def add(date, kind, agent, status, title, body, path):
    if (DENY_PATH.search(path) and kind != "drive") or SKIP_PATH.search(path):
        return
    if kind == "drive" and DENY_PATH.search(title):
        return
    if DENY_TEXT.search(title) or DENY_TEXT.search(body):
        return
    ITEMS.append(dict(date=date, kind=kind, agent=agent, status=status, title=clean(title, 200), body=clean(body, 900), path=path))


def script_summary(path):
    txt = head(path, 5000)
    com = [l.strip().lstrip("#'\"").strip() for l in txt.splitlines()[:40] if l.strip().startswith(("#", "'''", '"""'))
           and not l.startswith("#!")]
    outs = sorted(set(re.findall(r"[\w/\.\-]+\.(?:png|pdf|svg)", head(path, 60000))))[:12]
    return " ".join(com)[:700], outs


def crawl(root, maxdepth, agent, keep=None):
    if not os.path.isdir(root) or DENY_PATH.search(root):
        return
    stack = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        try:
            ents = list(os.scandir(d))
        except OSError:
            continue
        files = [e for e in ents if e.is_file(follow_symlinks=False) and not DENY_PATH.search(e.name) and (keep is None or keep(e))]
        dirs = [e for e in ents if e.is_dir(follow_symlinks=False) and e.name not in PRUNE_DIR
                and not e.name.startswith(".") and not DENY_PATH.search(e.name)]
        names = {e.name: e for e in files}
        # ---- directory row (task folder / figure folder): report head + file names
        rep = next((r for r in REPORT_NAMES if r in names), None)
        figs = [e for e in files if os.path.splitext(e.name)[1].lower() in FIG_EXT]
        dir_title = ""
        if d != root and (rep or figs):
            txt = head(names[rep].path) if rep else ""
            dir_title = title_of(txt, os.path.basename(d)) if rep else os.path.basename(d)
            try:
                mt = max(e.stat().st_mtime for e in ([names[rep]] if rep else figs))
            except OSError:
                mt = time.time()
            fl = " ".join(sorted(e.name for e in files)[:60])
            status = "report" if rep in ("REPORT.md", "final.md") else ("open" if rep == "prompt.md" else "dir")
            if "exit_code" in names:
                status = "exit=" + head(names["exit_code"].path, 8).strip()
            add(name_date(os.path.basename(d)) or mdate(mt), "task" if rep else "figdir", agent, status,
                f"{os.path.basename(d)}: {dir_title}" if rep else os.path.basename(d), txt[:800] + " FILES: " + fl, d)
        # ---- data-only directory row (no report, no figures): file names, so result tables like coef_all.fst are findable
        datas = [e for e in files if os.path.splitext(e.name[:-3] if e.name.endswith(".gz") else e.name)[1].lower() in DATA_EXT
                 or e.name.endswith((".fst", ".qs", ".rds"))]
        if d != root and not rep and not figs and datas:
            try:
                mt = max(e.stat().st_mtime for e in datas)
            except OSError:
                mt = time.time()
            ctx = ""
            par = os.path.dirname(d)
            for r_ in REPORT_NAMES:
                if os.path.exists(os.path.join(par, r_)):
                    ctx = title_of(head(os.path.join(par, r_), 2000), "")
                    break
            dn = sorted(e.name for e in datas)
            ex = sorted({os.path.splitext(x)[1] for x in dn})
            add(name_date(os.path.basename(d)) or mdate(mt), "data", agent, f"{len(dn)} files",
                f"{os.path.basename(d)}: " + " ".join(dn[:6]) + (f" ... ({len(dn)} {','.join(ex)})" if len(dn) > 6 else ""),
                f"data in {os.path.relpath(d, root)}; parent: {ctx} FILES: " + " ".join(dn[:60]), d)
        # ---- file rows
        if len(files) <= MAX_FILES_PER_DIR:
            stems = {}
            for e in files:
                st, ext = os.path.splitext(e.name)
                ext = ext.lower()
                if ext in FIG_EXT:
                    stems.setdefault(st, []).append(e)
                elif ext in SCRIPT_EXT:
                    com, outs = script_summary(e.path)
                    add(mdate(e.stat().st_mtime), "script", agent, "", e.name + (": " + com[:140] if com else ""),
                        com + (" OUTPUTS: " + " ".join(outs) if outs else ""), e.path)
                elif ext in TEXT_EXT and e.name != rep and e.stat().st_size < 5_000_000:
                    txt = head(e.path, 3000)
                    add(name_date(e.name) or mdate(e.stat().st_mtime), "doc", agent, "", f"{e.name}: {title_of(txt, e.name)}", txt[:500], e.path)
            for st, es in stems.items():
                es.sort(key=lambda e: e.name)
                exts = ",".join(os.path.splitext(e.name)[1][1:] for e in es)
                p = es[0].path if len(es) == 1 else os.path.join(d, st + ".{" + exts + "}")
                add(name_date(st) or name_date(d) or mdate(max(e.stat().st_mtime for e in es)), "fig", agent, "",
                    st, f"in {os.path.basename(d)}: {dir_title}", p)
        if depth < maxdepth:
            stack += [(e.path, depth + 1) for e in dirs]


def worktrees(repo):
    """Worktrees of a git repo: only files that are new or differ in size from the main checkout (unmerged work)."""
    WT, main = repo.get("worktrees"), repo["path"]
    if not WT or not os.path.isdir(WT):
        return
    known = [C.COORDINATOR, C.REMOTE_WORKER] + list(C.HM_WORKTREE_AGENTS)
    for w in sorted(os.listdir(WT)):
        wp = os.path.join(WT, w)
        agent = next((a for a in known if a and w.startswith(a)), "worktree")

        def keep(e, wp=wp):
            m = os.path.join(main, os.path.relpath(e.path, wp))
            try:
                return not os.path.exists(m) or os.path.getsize(m) != e.stat().st_size
            except OSError:
                return True
        crawl(wp, 5, agent + "/wt", keep)


def git(repo, *a):
    try:
        return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, timeout=120).stdout
    except Exception:
        return ""


def repo_git(repo):
    R = repo["path"]
    if not os.path.isdir(R):
        return
    wts = {}
    cur = None
    for l in git(R, "worktree", "list", "--porcelain").splitlines():
        if l.startswith("worktree "):
            cur = l[9:]
        elif l.startswith("branch ") and cur:
            wts[l[7:]] = cur
    merged = set(x.strip().lstrip("*+ ").strip() for x in git(R, "branch", "--merged", "HEAD").splitlines())
    out = git(R, "log", "--all", "--source", "--date=short", "--name-only", "--pretty=format:\x01%h|%ad|%S|%an|%s")
    for blk in out.split("\x01")[1:]:
        lines = blk.strip().splitlines()
        h, d, ref, an, subj = lines[0].split("|", 4)
        files = [f for f in lines[1:] if f.strip()]
        br = ref.replace("refs/heads/", "")
        agent = br.split("/")[0] if "/" in br else an
        add(d, "commit", agent, "merged" if br in merged else "unmerged", f"[{br} {h}] {subj}",
            "files: " + " ".join(files[:25]), wts.get(ref, R))


def manuscript_legends(repo):
    """Figure legends (![**Figure N ...**](image)) of the markdown files in <repo>/<manuscript_dir>, linked to scripts
    in <repo>/<scripts_dir> that mention the image."""
    if not repo.get("manuscript_dir"):
        return
    R = repo["path"]
    scripts = {}
    sd = os.path.join(R, repo.get("scripts_dir", "scripts"))
    for dp, dn, fn in os.walk(sd):
        for f in fn:
            if os.path.splitext(f)[1].lower() in SCRIPT_EXT:
                scripts[os.path.join(dp, f)] = head(os.path.join(dp, f), 80000)
    md = os.path.join(R, repo["manuscript_dir"])
    if not os.path.isdir(md):
        return
    for f in sorted(os.listdir(md)):
        if not f.endswith(".md"):
            continue
        p = os.path.join(md, f)
        txt = open(p, encoding="utf-8", errors="replace").read()
        d = mdate(os.path.getmtime(p))
        for m in re.finditer(r"!\[(\*\*(?:Supplementary )?Fig(?:ure|\.)? ?[\w\d]+.*?)\]\(([^)\s]+)\)", txt, re.S):
            leg, img = m.group(1), m.group(2)
            ip = os.path.normpath(os.path.join(md, img))
            stem = os.path.splitext(os.path.basename(ip))[0]
            pdir = os.path.basename(os.path.dirname(ip))
            sc = [os.path.basename(s) for s, t in scripts.items() if stem in t and pdir in t] or \
                 [os.path.basename(s) for s, t in scripts.items() if stem in t]
            num = re.match(r"\*\*((?:Supplementary )?Fig(?:ure|\.)? ?[\w\d]+)", leg).group(1)
            lt = re.sub(r"\((?:related|v1\.1)[^)]*\)", "", leg.replace("*", ""))
            lt = re.sub(r"^(?:Supplementary )?Fig(?:ure|\.)? ?[\w\d]+\.?", "", lt)
            sdir = os.path.basename(sd)
            add(d, "legend", "manuscript", f, f"{num} [{f}]: {clean(lt.lstrip(' .'), 140)}",
                leg.replace("*", "")[:700] + " SCRIPTS: " + " ".join(sorted(sc)[:6]) + " IMAGE: " + ip,
                ip + (f"  <- {sdir}/" + sorted(sc)[-1] if sc else ""))


def git_repos():
    for repo in GIT_REPOS:
        for fn in (worktrees, repo_git, manuscript_legends):
            try:
                fn(repo)
            except Exception as e:  # one broken source must not stop the catalog
                print(f"source {fn.__name__} ({repo['path']}) failed: {e}", file=sys.stderr)


def boards():
    files = []
    for g in C.HM_BOARD_FILES:
        g = X(g)
        files += sorted(glob.glob(g if os.path.isabs(g) else os.path.join(X(C.WORKSPACE), g)))
    for p in files:
        if not os.path.isfile(p):
            continue
        fd = mdate(os.path.getmtime(p))
        sec, day = "", fd
        agent = os.path.basename(p)[:-3]
        for i, l in enumerate(open(p, encoding="utf-8", errors="replace"), 1):
            s = l.strip()
            if s.startswith("#"):
                sec = s.lstrip("# ")
                day = name_date(s) or day
                continue
            if len(s) < 40 or not s.startswith(("-", "*", "|")):
                continue
            day = name_date(s[:30]) or day
            add(name_date(s) if name_date(s) and s.startswith("|") else day, "board", agent, sec[:40], s.lstrip("-*| ")[:200], s, f"{p}:{i}")


def memory():
    md = C.HM_MEMORY_DIR
    if not md or not os.path.isdir(md):
        return
    for f in sorted(os.listdir(md)):
        if f.endswith(".md") and f != "MEMORY.md":
            p = os.path.join(md, f)
            txt = head(p, 3000)
            desc = re.search(r"description:\s*(.+)", txt)
            add(mdate(os.path.getmtime(p)), "memory", C.COORDINATOR, "", f"{f[:-3]}: {desc.group(1) if desc else title_of(txt, f)}", txt[:900], p)


def transcripts(con_old):
    """The owner's own prompts (human-typed) from session transcripts ([hivemind].transcripts_dir, *.jsonl);
    incremental by byte offset, cached in chat.tsv."""
    MEM = C.HM_TRANSCRIPTS_DIR
    cache = C.hm_data("chat.tsv")
    offs_p = C.hm_data("chat_offsets.json")
    offs = json.load(open(offs_p)) if os.path.exists(offs_p) else {}
    with open(cache, "a", encoding="utf-8") as out:
        for f in (sorted(os.listdir(MEM)) if MEM and os.path.isdir(MEM) else []):
            if not f.endswith(".jsonl"):
                continue
            p = os.path.join(MEM, f)
            size = os.path.getsize(p)
            o = offs.get(f, 0)
            if o > size:
                o = 0
            if o == size:
                continue
            with open(p, "rb") as fh:
                fh.seek(o)
                n = 0
                while True:
                    pos = fh.tell()
                    line = fh.readline()
                    if not line:
                        break
                    if not line.endswith(b"\n"):
                        fh.seek(pos)
                        break
                    n += 1
                    if b'"type":"user"' not in line[:600] or b'"kind":"human"' not in line:
                        continue
                    try:
                        j = json.loads(line)
                    except ValueError:
                        continue
                    c = j.get("message", {}).get("content")
                    if isinstance(c, list):
                        c = " ".join(x.get("text", "") for x in c if isinstance(x, dict) and x.get("type") == "text")
                    if not isinstance(c, str) or len(c) < 15 or c.lstrip().startswith("<"):
                        continue
                    out.write(f"{j.get('timestamp', '')[:16]}\t{f[:8]}\t{clean(c, 700)}\n")
                offs[f] = fh.tell()
    json.dump(offs, open(offs_p, "w"))
    for l in open(cache, encoding="utf-8"):
        ts, sid, text = l.rstrip("\n").split("\t", 2)
        add(ts[:10], "ask", C.OWNER, ts[11:16], text[:200], text, f"{MEM}/{sid}*.jsonl @{ts}")


def drive():
    """Optional: drive.tsv / plan_doc.txt written by [hivemind].drive_cmd (see hw_config)."""
    root = C.HM_DRIVE_ROOT_NAME
    p = C.hm_data("drive.tsv")
    byid, kids = {}, {}

    def fpath(i, n=0):
        r = byid.get(i)
        if not r or n > 12:
            return root
        return fpath(r[3], n + 1) + "/" + r[1]
    if os.path.exists(p):
        rows = [l.rstrip("\n").split("\t") for l in open(p, encoding="utf-8")][1:]
        byid = {r[0]: r for r in rows if len(r) >= 6}
        for r in byid.values():
            kids.setdefault(r[3], []).append(r)
        for r in byid.values():
            isdir = r[2].endswith("folder")
            url = ("https://drive.google.com/drive/folders/" if isdir else "https://drive.google.com/file/d/") + r[0]
            if isdir:
                ch = sorted(kids.get(r[0], []), key=lambda x: x[4], reverse=True)
                add(r[4][:10], "drive", "drive", "folder", f"Drive folder {fpath(r[0])} ({len(ch)} items)",
                    "contains: " + " ".join(c[1] for c in ch[:40]), f"gdrive:{fpath(r[0])}  {url}")
            else:
                add(name_date(r[1]) or r[4][:10], "drive", "drive", "on-drive", r[1], "Google Drive " + fpath(r[0]), f"gdrive:{fpath(r[0])}  {url}")
    lay = sorted(fpath(r[0]) + f" ({len(kids.get(r[0], []))})" for r in byid.values() if r[2].endswith("folder"))
    if lay:
        add(mdate(os.path.getmtime(p)), "drive", "drive", "layout", f"Drive folder structure / layout convention of {root}: "
            + "; ".join(x.replace(root + "/", "") for x in lay)[:400], "folders with item counts: " + "; ".join(lay),
            f"gdrive:{root}" + (f"  {C.HM_DRIVE_ROOT_URL}" if C.HM_DRIVE_ROOT_URL else ""))
    p = C.hm_data("plan_doc.txt")
    if os.path.exists(p):
        d = mdate(os.path.getmtime(p))
        secs, cur = [], None
        for l in open(p, encoding="utf-8-sig", errors="replace"):
            s_ = l.strip()
            if re.match(r"(?i)^(figure|fig\.?|supp)\b.{0,70}$", s_):
                cur = [s_, []]; secs.append(cur)
            elif s_ and cur:
                cur[1].append(s_)
        t0 = C.HM_PLAN_DOC_TITLE
        for t, b in secs:
            add(d, "plan", "gdoc", "plan-doc", f"{t0} (Google doc): {t}: " + " | ".join(b)[:120], t + " " + " | ".join(b),
                f"gdoc:{t0}" + (f"  {C.HM_PLAN_DOC_URL}" if C.HM_PLAN_DOC_URL else ""))


def pkg_functions():
    """One row per R function of the [hivemind].func_roots package checkouts (roxygen title + description); kind 'func'."""
    for fr in C.HM_FUNC_ROOTS:
        d = X(fr["path"]).rstrip("/")
        pkg = fr.get("name") or os.path.basename(d)
        rd = os.path.join(d, "R") if os.path.isdir(os.path.join(d, "R")) else d
        if not os.path.isdir(rd):
            continue
        for f in sorted(os.listdir(rd)):
            if not f.endswith((".R", ".r")):
                continue
            p = os.path.join(rd, f)
            try:
                lines = open(p, encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                continue
            md = mdate(os.path.getmtime(p))
            rox = []
            for i, l in enumerate(lines):
                if l.startswith("#'"):
                    rox.append(l[2:].strip()); continue
                m = re.match(r"^([A-Za-z.][\w.]*)\s*(?:<-|=)\s*function\s*\(", l)
                if m:
                    tl = [x for x in rox if x and not x.startswith("@")]
                    tt = next((x[6:].strip() for x in rox if x.startswith("@title")), tl[0] if tl else "")
                    exp = any(x.startswith("@export") for x in rox)
                    add(md, "func", pkg, "export" if exp else "internal", f"{pkg}::{m.group(1)}" + (f": {tt}" if tt else ""),
                        " ".join(tl[1:])[:500] + f" FILE: R/{f}", f"{p}:{i + 1}")
                if l.strip() and not l.startswith("#'"):
                    rox = []


PRODUCT_TAGS = []   # (path, keywords) for product rows; merged into the curated tags at build time


def products():
    """Stored DATA PRODUCTS (products.tsv from products_build.py): one row per product type, kind 'product'.
    products.tsv older than 24 h (or missing) and [hivemind].products_root set -> products_build.py is started detached
    at nice 19; this build uses the old file."""
    p = C.hm_data("products.tsv")
    pscript = C.plugin_script("products_build.py")
    if C.HM_PRODUCTS_ROOT and pscript and (not os.path.exists(p) or time.time() - os.path.getmtime(p) > 86400):
        lk = C.hm_data(".products_build.started")
        if not os.path.exists(lk) or time.time() - os.path.getmtime(lk) > 3 * 3600:
            open(lk, "w").close()
            subprocess.Popen(["nice", "-n", "19", sys.executable, pscript, "--quiet"], cwd=HMD,
                             stdout=subprocess.DEVNULL, stderr=open(C.hm_data(".products_build.log"), "w"), start_new_session=True)
    if not os.path.exists(p):
        return
    hdr = None
    for l in open(p, encoding="utf-8"):
        if l.startswith("#"):
            continue
        x = l.rstrip("\n").split("\t")
        if hdr is None:
            hdr = x; continue
        r = dict(zip(hdr, x))
        path = r.get("example") or r.get("pattern", "")
        if not path:
            continue
        title = f"{r['title']} [{r['pattern']}]"
        body = (f"TAGS: {r.get('tags','')}. {r.get('contains','')} KEY: {r.get('key','')}. COLUMNS: {r.get('columns','')[:250]}. "
                f"PRODUCER: {r.get('producer','')}. COVERAGE: {r.get('coverage','')[:200]}. Stored data product (existing precomputed file); "
                f"scope {r.get('scope','')}; catalog products.tsv {r.get('id','')}")
        add(r.get("updated") or None, "product", "data", r.get("scope", "") + ("" if r.get("status") == "documented" else "-auto"), title, body, path)
        if r.get("status") == "documented":
            PRODUCT_TAGS.append((path, "stored existing data product " + r.get("tags", "") + " " + r.get("pattern", "").replace("/", " ")))


def notes():
    """Hand-curated pointers (hm note ...): date<TAB>text<TAB>path."""
    p = C.hm_data("notes.tsv")
    if os.path.exists(p):
        for l in open(p, encoding="utf-8"):
            x = l.rstrip("\n").split("\t")
            if len(x) >= 3:
                add(x[0], "note", C.COORDINATOR, "curated", x[1], x[1], x[2])


def main():
    t0 = time.time()
    quiet = "--quiet" in sys.argv
    import fcntl
    os.makedirs(HMD, exist_ok=True)
    lock = open(C.hm_data(".build.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another hm_build is running")
    if "--drive" in sys.argv and C.HM_DRIVE_CMD:
        r = subprocess.run(["nice", "-n", "19", "sh", "-c", C.HM_DRIVE_CMD], cwd=HMD, env=dict(os.environ, HM_HOME=HMD),
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0 and not quiet:
            print("drive listing failed (kept old drive.tsv):", r.stderr[-300:], file=sys.stderr)
    for root, depth, agent in ROOTS:
        t1 = time.time(); n0 = len(ITEMS)
        crawl(root, depth, agent)
        if "--timing" in sys.argv:
            print(f"  {time.time()-t1:6.1f}s {len(ITEMS)-n0:6d} rows  {root}", file=sys.stderr, flush=True)
    for fn in (git_repos, boards, memory, drive, notes, pkg_functions, products):
        try:
            fn()
        except Exception as e:  # one broken source must not stop the catalog
            print(f"source {fn.__name__} failed: {e}", file=sys.stderr)
    try:
        transcripts(None)
    except Exception as e:
        print(f"source transcripts failed: {e}", file=sys.stderr)
    # dedupe by (kind, path)
    seen, items = set(), []
    for it in ITEMS:
        k = (it["kind"], it["path"], it["title"])
        if k not in seen:
            seen.add(k); items.append(it)
    tmp = DB + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    # v2 (2026-11-26): tp / tb = precomputed query tokens (title+path / body) incl. concept tags (qq<concept>) and curated tags.txt keywords
    con.execute("create table items(id integer primary key, date text, kind text, agent text, status text, title text, body text, path text, tp text, tb text)")
    con.execute("create virtual table fts using fts5(title, ptok, body, tokenize='porter unicode61', content='')")
    cmap = load_concepts()
    ctags = load_tags() + [(p_, k_) for p_, k_ in PRODUCT_TAGS]
    for i, it in enumerate(items, 1):
        p0 = it["path"].split("  ")[0]
        kw = " ".join(k for tp_, k in ctags if p0 == tp_ or p0.startswith(tp_ + ":") or (tp_.endswith("/**") and p0.startswith(tp_[:-2])))
        ttl = toks(it["title"] + " " + kw)
        ptk = toks(p0 + " " + it["kind"] + " " + it["agent"] + " " + (it["date"] or ""))
        ct_t = concept_tags(it["title"] + " " + kw + " " + os.path.basename(p0), cmap)
        ct_b = [t for t in concept_tags(it["body"], cmap) if t not in ct_t]
        bt = toks(it["body"])
        con.execute("insert into items values(?,?,?,?,?,?,?,?,?,?)", (i, it["date"], it["kind"], it["agent"], it["status"], it["title"], it["body"],
                    it["path"], ttl + " " + ptk + " " + " ".join(ct_t) + (" qqcurated" if kw else ""), bt + " " + " ".join(ct_b)))
        con.execute("insert into fts(rowid,title,ptok,body) values(?,?,?,?)", (i, ttl + " " + " ".join(ct_t), ptk, bt + " " + " ".join(ct_b)))
    con.execute("create table meta(k text primary key, v text)")
    con.execute("insert into meta values('built', ?)", (dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),))
    con.commit(); con.close()
    os.replace(tmp, DB)
    with open(DB[:-7] + ".tsv.tmp", "w", encoding="utf-8") as f:
        for it in sorted(items, key=lambda x: x["date"] or "", reverse=True):
            f.write("\t".join([it["date"] or "", it["kind"], it["agent"], it["status"], it["title"], it["path"]]) + "\n")
    os.replace(DB[:-7] + ".tsv.tmp", DB[:-7] + ".tsv")
    if not quiet:
        kinds = {}
        for it in items:
            kinds[it["kind"]] = kinds.get(it["kind"], 0) + 1
        print(f"hivemind catalog: {len(items)} rows in {time.time()-t0:.0f}s  " + " ".join(f"{k}={v}" for k, v in sorted(kinds.items())))


if __name__ == "__main__":
    main()
