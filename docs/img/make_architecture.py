#!/usr/bin/env python3
"""Generate docs/img/architecture.svg and architecture.png.

The layout is defined once, here, as a flat list of drawing primitives
(rounded rectangles, text, polylines, arrowheads). The SVG is written directly
from that list (standard library only). The PNG is drawn from the very same
list by render_architecture.R (R grid + cairo), so the two cannot drift apart.

    python3 docs/img/make_architecture.py            # SVG + PNG
    python3 docs/img/make_architecture.py --svg-only # no R needed

The figure sits on an opaque light card, so it reads the same on light and
dark README themes. All sizes are in px of a 1600 px wide canvas.
"""
import math
import os
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1200, 560
FONT = "Inter, Helvetica, Arial, sans-serif"

# ---------------------------------------------------------------- palette
CARD = "#FFFFFF"
CARD_EDGE = "#D5DAE0"
INK = "#1F2933"      # box titles
INK2 = "#48535F"     # second lines, arrow labels
ARROW = "#56616D"
WHITE = "#FFFFFF"
# group: (panel fill, stroke, header text)
GREY = ("#F0F2F5", "#8793A0", "#3D4852")
CORE = ("#F8F9FB", "#AEB7C1", "#1F2933")
BLUE = ("#E4EDF7", "#4F7CAC", "#2B5682")     # coordination
GREEN = ("#E1F1EA", "#3F8F75", "#1F6450")    # memory / recall
PURPLE = ("#ECE7F6", "#7A62B0", "#523C88")   # hooks
AMBER = ("#FAEBD7", "#BD7C33", "#7F4B12")    # guards, budgets, watchers

prims = []  # the single source of truth for both renderers


def rect(x, y, w, h, fill, stroke, rx=10, sw=1.5, dash=False):
    prims.append(dict(k="rect", x=x, y=y, w=w, h=h, rx=rx, fill=fill,
                      stroke=stroke, sw=sw, dash=int(dash)))


def text(x, y, s, size=13, bold=False, fill=INK, anchor="start"):
    prims.append(dict(k="text", x=x, y=y, s=s, size=size, bold=int(bold),
                      fill=fill, anchor=anchor))


def panel(x, y, w, h, colours, title, dash=False, title_size=13):
    rect(x, y, w, h, colours[0], colours[1], rx=14, dash=dash)
    if title:
        text(x + 16, y + 23, title, size=title_size, bold=True, fill=colours[2])


def box(x, y, w, h, colours, title, subs=(), dash=False, fill=WHITE):
    """White rounded box, bold title and optional second lines, centred."""
    rect(x, y, w, h, fill, colours[1], rx=9, dash=dash)
    title = [title] if isinstance(title, str) else list(title)
    lines = [(t, 14.5, True, INK) for t in title] + [(s, 13, False, INK2) for s in subs]
    step = 17.5
    y0 = y + h / 2 - step * (len(lines) - 1) / 2 + 5
    for i, (s, size, bold, col) in enumerate(lines):
        text(x + w / 2, y0 + i * step, s, size=size, bold=bold, fill=col, anchor="middle")


def arrow(points, start=False, end=True, dash=False, colour=ARROW, sw=1.8):
    """Polyline with filled triangular heads (drawn as polygons, no markers)."""
    pts = [list(p) for p in points]
    heads = []
    L, HW = 10.0, 4.6

    def head(tip, frm):
        dx, dy = tip[0] - frm[0], tip[1] - frm[1]
        n = math.hypot(dx, dy)
        ux, uy = dx / n, dy / n
        bx, by = tip[0] - ux * L, tip[1] - uy * L
        heads.append([(tip[0], tip[1]), (bx - uy * HW, by + ux * HW), (bx + uy * HW, by - ux * HW)])
        return [tip[0] - ux * (L - 1), tip[1] - uy * (L - 1)]  # shorten the shaft

    if end:
        pts[-1] = head(points[-1], points[-2])
    if start:
        pts[0] = head(points[0], points[1])
    prims.append(dict(k="line", pts=pts, stroke=colour, sw=sw, dash=int(dash)))
    for h in heads:
        prims.append(dict(k="poly", pts=h, fill=colour))


def label(x, y, lines, anchor="start"):
    lines = [lines] if isinstance(lines, str) else lines
    for i, s in enumerate(lines):
        text(x, y + i * 15, s, size=12.5, fill=INK2, anchor=anchor)


# ================================================================= layout
rect(0.75, 0.75, W - 1.5, H - 1.5, CARD, CARD_EDGE, rx=22, sw=1.5)  # opaque card

# ---- left: agents ---------------------------------------------------------
panel(32, 32, 250, 400, GREY, "AGENTS")
box(48, 70, 218, 76, GREY, "Coordinator", ["Claude Code"])
box(48, 160, 218, 76, GREY, "Sub-agents + workers", ["Claude, Codex, API"])
box(48, 250, 218, 76, GREY, "Agents of other users", ["other containers"], fill=GREY[0])
box(48, 340, 218, 76, GREY, "Owner (human)", ["terminal / phone"], fill=GREY[0])

# ---- centre: the core -------------------------------------------------------
panel(330, 32, 570, 400, CORE, "")
text(350, 63, "hivewright", size=19, bold=True, fill=INK)
text(458, 63, "core: generic, stdlib only", size=14, fill=INK2)
panel(346, 84, 538, 124, BLUE, "COORDINATE")
box(360, 120, 118, 74, BLUE, "Messages", ["+ acks"])
box(488, 120, 118, 74, BLUE, "Locks", ["+ install gate"])
box(616, 120, 118, 74, BLUE, "Job runner", ["+ handoffs"])
box(744, 120, 126, 74, BLUE, "Task board", ["one truth"])
panel(346, 222, 262, 196, GREEN, "REMEMBER")
box(360, 258, 234, 70, GREEN, "Shared catalog (hm)", ["what was done before"])
box(360, 338, 234, 70, GREEN, "Recall hook", ["rules + earlier work"])
panel(622, 222, 262, 196, AMBER, "GUARD")
box(636, 258, 234, 70, AMBER, "Hooks + stop guard", ["waiter lint, wake-up"])
box(636, 338, 234, 70, AMBER, "Budgets + watchers", ["memory, API, stalls"])

# ---- right: plugins -----------------------------------------------------------
panel(948, 32, 220, 400, PURPLE, "PLUGINS")
box(964, 70, 188, 76, PURPLE, "bioinformatics", ["source cache, R gate"], dash=True)
box(964, 160, 188, 76, PURPLE, "discord", ["phone chat bridge"], dash=True)
box(964, 250, 188, 76, PURPLE, "ml-lab (sketch)", ["runs, eval gates"], dash=True)
box(964, 340, 188, 76, PURPLE, "your field", ["plugin.json"], dash=True)

# ---- bottom: plain files ----------------------------------------------------------
panel(32, 472, 1136, 56, GREY, "")
text(600, 506, "Shared state: plain files with atomic writes (inboxes, locks, jobs, board, catalog)",
     size=14.5, bold=True, fill=INK, anchor="middle")

# ---- flows -----------------------------------------------------------------------
arrow([(282, 108), (330, 108)], start=True)
arrow([(282, 198), (330, 198)], start=True)
arrow([(282, 288), (330, 288)], start=True)
arrow([(282, 378), (330, 378)], start=True)
arrow([(900, 240), (948, 240)], start=True, dash=True)
arrow([(600, 432), (600, 472)], start=True)

# ================================================================ checks
def _lum(hexcol):
    v = [int(hexcol[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    v = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in v]
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]


def contrast(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def check():
    fills = {p["fill"] for p in prims if p["k"] == "rect"}
    worst = min(contrast(p["fill"], f) for p in prims if p["k"] == "text" for f in fills)
    assert worst >= 4.5, "text contrast %.2f < 4.5" % worst
    assert min(p["size"] for p in prims if p["k"] == "text") >= 12
    return worst


# ================================================================ writers
def write_svg(path):
    o = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
         'role="img" aria-labelledby="t d" font-family="%s">' % (W, H, W, H, FONT),
         '<title id="t">hivewright architecture</title>',
         '<desc id="d">Agents on the left use the hivewright core (coordination, memory, guards), '
         'which keeps all state in plain files and loads optional field plugins on the right.</desc>']
    f = lambda v: ("%.2f" % v).rstrip("0").rstrip(".")
    for p in prims:
        if p["k"] == "rect":
            o.append('<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s" stroke="%s" '
                     'stroke-width="%s"%s/>' % (f(p["x"]), f(p["y"]), f(p["w"]), f(p["h"]), f(p["rx"]),
                                                p["fill"], p["stroke"], f(p["sw"]),
                                                ' stroke-dasharray="6 4"' if p["dash"] else ""))
        elif p["k"] == "text":
            o.append('<text x="%s" y="%s" font-size="%s"%s fill="%s"%s>%s</text>' % (
                f(p["x"]), f(p["y"]), f(p["size"]), ' font-weight="700"' if p["bold"] else "",
                p["fill"], "" if p["anchor"] == "start" else ' text-anchor="%s"' % p["anchor"],
                escape(p["s"])))
        elif p["k"] == "line":
            o.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s"%s/>' % (
                " ".join("%s,%s" % (f(x), f(y)) for x, y in p["pts"]), p["stroke"], f(p["sw"]),
                ' stroke-dasharray="6 4"' if p["dash"] else ""))
        elif p["k"] == "poly":
            o.append('<polygon points="%s" fill="%s"/>' % (
                " ".join("%s,%s" % (f(x), f(y)) for x, y in p["pts"]), p["fill"]))
    o.append("</svg>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(o) + "\n")


def write_tsv(path):
    """One primitive per row for render_architecture.R."""
    cols = ["k", "x", "y", "w", "h", "rx", "fill", "stroke", "sw", "dash", "size", "bold", "anchor", "pts", "s"]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\t".join(cols) + "\n")
        for p in prims:
            q = dict(p)
            if "pts" in q:
                q["pts"] = ";".join("%.2f,%.2f" % (x, y) for x, y in q["pts"])
            fh.write("\t".join(str(q.get(c, "NA")) for c in cols) + "\n")


if __name__ == "__main__":
    worst = check()
    svg = os.path.join(HERE, "architecture.svg")
    write_svg(svg)
    print("wrote", svg, "(%d primitives, min text contrast %.1f:1)" % (len(prims), worst))
    if "--svg-only" not in sys.argv:
        with tempfile.TemporaryDirectory(dir=os.environ.get("HIVEWRIGHT_TMP")) as tmp:
            tsv = os.path.join(tmp, "layout.tsv")
            write_tsv(tsv)
            png = os.path.join(HERE, "architecture.png")
            subprocess.run(["Rscript", "--vanilla", os.path.join(HERE, "render_architecture.R"),
                            tsv, png, str(W), str(H)], check=True)
            print("wrote", png)
