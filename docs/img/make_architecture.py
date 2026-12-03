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
W, H = 1600, 948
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

# ---- left column: agents ------------------------------------------------
panel(32, 32, 280, 404, GREY, "AGENTS")
AX, AW = 48, 248
box(AX, 84, AW, 72, GREY, "Coordinator agent", ["Claude Code"])
box(AX, 172, AW, 72, GREY, "Sub-agents")
box(AX, 260, AW, 72, GREY, "Codex worker")
box(AX, 348, AW, 72, GREY, "Headless tasks", ["claude -p / codex exec / API"])
box(AX, 578, AW, 82, GREY, "Owner (human)", ["Discord / phone"], fill=GREY[0])
box(AX, 680, AW, 72, GREY, "Agents of other users", ["other containers"], fill=GREY[0])

# ---- centre: the core ---------------------------------------------------
panel(384, 32, 1184, 668, CORE, "")
text(404, 63, "hivewright", size=19, bold=True, fill=INK)
text(512, 63, "core", size=14, fill=INK2)
# legend
prims.append(dict(k="line", pts=[[1386, 58], [1424, 58]], stroke=GREY[1], sw=1.5, dash=1))
text(1432, 62.5, "optional plugin", size=12.5, fill=INK2)

# row 1: hooks | guards and budgets | watchers
panel(404, 84, 430, 222, PURPLE, "HOOKS  (Claude Code)")
hooks = [
    ("SessionStart", "context + handoff brief"),
    ("UserPromptSubmit / PreToolUse(Agent)", "recall injection"),
    ("Stop", "stop guard + self-re-arming inbox waiter"),
    ("PreCompact", "handoff"),
    ("PreToolUse(Bash)", "waiter lint"),
]
for i, (name, what) in enumerate(hooks):
    y = 118 + i * 36
    rect(416, y, 406, 30, WHITE, PURPLE[1], rx=7, sw=1.2)
    text(426, y + 20, name, size=13, bold=True, fill=INK)
    text(812, y + 20, what, size=13, fill=INK2, anchor="end")
STOP_Y = 118 + 2 * 36 + 15

panel(904, 84, 410, 222, AMBER, "GUARDS AND BUDGETS")
box(920, 124, 183, 78, AMBER, ["Capacity / urgency", "guard"])
box(1115, 124, 183, 78, AMBER, "Resource budget", ["shared memory /", "CPU claims"])
box(920, 214, 183, 78, AMBER, "API spend guard")
box(1115, 214, 183, 78, AMBER, "Process sweep")

panel(1334, 84, 214, 222, AMBER, "WATCHERS")
box(1350, 124, 182, 78, AMBER, "Presence supervisor", ["quiet hours"])
box(1350, 214, 182, 78, AMBER, "Progress watch", ["stalled jobs"])

# row 2: coordination
panel(404, 356, 1144, 132, BLUE, "COORDINATION")
CY, CH = 390, 82
box(420, CY, 242, CH, BLUE, "Messages + acks", ["inboxes"])
box(772, CY, 242, CH, BLUE, "Job runner", ["frozen argv, --after chains,", "DONE handoffs"])
box(1030, CY, 242, CH, BLUE, "Task board", ["single source of truth"])
box(1288, CY, 242, CH, BLUE, "Leased locks + install gate")

# row 3: plugins and memory
RY, RH = 578, 82
box(420, RY, 242, RH, GREY, "Discord bridge", ["plugin"], dash=True)
panel(772, 544, 500, 132, GREEN, "MEMORY / RECALL")
box(788, RY, 228, RH, GREEN, "hivemind catalog (hm)", ["earlier scripts, reports, figures,", "notes; personal indices"])
box(1028, RY, 228, RH, GREEN, "recall", ["rules + done before +", "code + versions"])
box(1288, RY, 242, RH, GREY, "R install gate", ["plugin"], dash=True)

# ---- bottom band: shared state on disk -----------------------------------
panel(32, 784, 1536, 132, GREY, "SHARED STATE ON DISK")
SY, SH = 824, 76
box(48, SY, 336, SH, GREY, "External mailbox", ["world-writable, signed messages"])
box(504, SY, 336, SH, GREY, "state/", ["inboxes, locks, jobs, logs"])
box(860, SY, 336, SH, GREY, "hivemind data", ["catalog, notes, indices"])
box(1216, SY, 336, SH, GREY, "Source cache", ["shared HTTP records"])

# ---- flows ----------------------------------------------------------------
# hooks wake the coordinator
arrow([(404, 120), (296, 120)])
label(349, 94, ["wake +", "context"], anchor="middle")
# agents <-> messages
arrow([(312, 414), (420, 414)], start=True)
label(349, 404, "messages", anchor="middle")
# guards block a Stop
arrow([(904, STOP_Y), (834, STOP_Y)])
label(869, STOP_Y - 24, ["block", "a Stop"], anchor="middle")
# guards read board + jobs
arrow([(1022, 356), (1022, 306)])
label(1034, 336, "read board + jobs")
# job runner -> messages
arrow([(772, 431), (662, 431)])
label(717, 421, "DONE handoff", anchor="middle")
# Discord bridge <-> inbox ; owner <-> Discord bridge
arrow([(541, RY), (541, CY + CH)], start=True)
label(553, 536, "to / from inbox")
arrow([(296, 619), (420, 619)], start=True)
label(349, 609, "notify / reply", anchor="middle")
# R install gate plugs into the install gate
arrow([(1409, RY), (1409, CY + CH)], dash=True)
label(1421, 536, "R packages")
# coordination <-> state on disk
arrow([(717, 488), (717, SY)], start=True)
label(729, 746, "read / write state")
# hm / recall read the catalog
arrow([(1022, SY), (1022, 676)])
label(1034, 746, "read catalog + notes")
# other users' agents <-> external mailbox <-> inboxes
arrow([(260, 752), (260, SY)], start=True)
label(248, 772, "signed messages", anchor="end")
arrow([(384, SY + SH / 2), (504, SY + SH / 2)], start=True)
label(444, SY + SH / 2 - 10, "verify, deliver", anchor="middle")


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
         '<desc id="d">Agents on the left talk to the hivewright core (hooks, guards and budgets, '
         'watchers, coordination, memory and recall, optional plugins), which keeps all shared '
         'state on disk.</desc>']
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
