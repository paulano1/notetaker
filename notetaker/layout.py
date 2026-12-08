"""Lay a structured board out like a tidy whiteboard and emit a display list.

Both renderers, Manim and the browser's SVG, draw the same display list, so
what you scrub through in the viewer is what the animation shows.

Coordinates are board units, origin top-left, y pointing down. Every primitive
carries a group key `g`, such as `item:<section>:<item>` or `section:<id>`.
The Manim renderer matches groups between steps to animate edits,
strike-throughs and moves instead of redrawing the board.
"""

from __future__ import annotations

import textwrap

COLS, COL_W, GAP, MARGIN = 3, 6.4, 0.5, 0.75
PAD = 0.36               # inside a zone
CHAR = 0.53              # average glyph width, in em
LH = 1.36                # line height, in em
S_ITEM, S_HEAD, S_TEXT, S_NOTE, S_BOX, S_TITLE, S_SUB = 0.28, 0.30, 0.30, 0.235, 0.25, 0.64, 0.27

# A facilitator's marker set: ink for words, colour only where it carries meaning.
INK = "#1c2128"
NOTE = "#5f6670"          # secondary text: answers, reasons, owners
MUTED = "#9aa1a9"         # dropped / finished
FAINT = "#e4e1d9"         # hairlines
BLUE = "#2457d6"          # questions
GREEN = "#1f7a4d"         # decisions, done
RED = "#c2412d"           # risks
AMBER = "#b7791f"         # open actions
ZONE_FILL = "#ffffff"
ZONE_STROKE = "#e7e3da"
BOARD_BG = "#f7f5f0"
PURPLE = NOTE             # kept for older imports

MARK = {  # item type -> (glyph, colour)
    "idea": ("•", MUTED), "fact": ("•", MUTED), "question": ("?", BLUE), "risk": ("!", RED),
    "decision": ("✓", GREEN), "action": ("•", AMBER),
}
ZONE_TONES = [  # (words in a zone title or id, tab colour)
    (("decision", "decided", "agreed", "outcome", "conclusion"), GREEN),
    (("risk", "concern", "blocker", "issue", "problem"), RED),
    (("question", "open", "unknown", "unclear", "parking"), BLUE),
    (("next", "action", "todo", "to do", "follow", "owner", "task"), AMBER),
]


def wrap(text: str, width: float, size: float) -> list[str]:
    n = max(6, int(width / (size * CHAR)))
    return textwrap.wrap(text, n, break_long_words=True, break_on_hyphens=False) or [""]


def text_w(s: str, size: float) -> float:
    return len(s) * size * CHAR


class _Out:
    def __init__(self) -> None:
        self.prims: list[dict] = []

    def text(self, g, x, y, s, size, color=INK, bold=False, italic=False, maxw=None):
        self.prims.append({"t": "text", "g": g, "x": round(x, 3), "y": round(y, 3), "text": s, "size": size,
                           "color": color, "bold": bold, "italic": italic, "maxw": round(maxw, 3) if maxw else None})

    def rect(self, g, x, y, w, h, fill="none", stroke=INK, sw=1.0, r=0.12, dash=False):
        self.prims.append({"t": "rect", "g": g, "x": round(x, 3), "y": round(y, 3), "w": round(w, 3), "h": round(h, 3),
                           "fill": fill, "stroke": stroke, "sw": sw, "r": r, "dash": dash})

    def line(self, g, x1, y1, x2, y2, color=INK, sw=1.5, arrow=False, dash=False):
        self.prims.append({"t": "line", "g": g, "x1": round(x1, 3), "y1": round(y1, 3), "x2": round(x2, 3),
                           "y2": round(y2, 3), "color": color, "sw": sw, "arrow": arrow, "dash": dash})


def zone_tone(sec: dict) -> str:
    words = f"{sec.get('id', '')} {sec.get('title', '')}".lower()
    for keys, color in ZONE_TONES:
        if any(k in words for k in keys):
            return color
    return INK


# ------------------------------------------------------------------ zones
def _paragraph(o: _Out, g, x, y, w, text, size, color=INK, strike=False, bold=False, italic=False) -> float:
    lines = wrap(text, w, size)
    for i, ln in enumerate(lines):
        ty = y + i * size * LH
        o.text(g, x, ty, ln, size, color, bold=bold, italic=italic, maxw=w)
        if strike:
            o.line(g, x - 0.03, ty + size * 0.58, x + min(w, text_w(ln, size)) + 0.03, ty + size * 0.58,
                   color=MUTED, sw=1.3)
    return len(lines) * size * LH


def _tail(o: _Out, g, x, y, w, text, size, color, tail, tail_color) -> float:
    """A paragraph with a quieter tail (an owner) on the same line when it fits."""
    lines = wrap(text, w, size)
    for i, ln in enumerate(lines):
        o.text(g, x, y + i * size * LH, ln, size, color, maxw=w)
    h = len(lines) * size * LH
    if tail:
        tsize = size * 0.86
        last_w = text_w(lines[-1], size)
        if last_w + 0.22 + text_w(tail, tsize) <= w:
            o.text(g, x + last_w + 0.22, y + (len(lines) - 1) * size * LH + (size - tsize) * 0.7, tail, tsize, NOTE,
                   bold=True)
        else:
            o.text(g, x, y + h, tail, tsize, NOTE, bold=True)
            h += tsize * LH
    return h


def _mark(o: _Out, g, x, y, size, kind: str, color: str) -> None:
    """Item marker: a dot, a glyph, or a checkbox (empty or ticked)."""
    if kind == "dot":
        d = size * 0.26
        o.rect(g, x + 0.05, y + size * 0.5 - d / 2 + 0.01, d, d, fill=color, stroke=color, sw=0.5, r=d / 2)
    elif kind in ("box", "done"):
        b = size * 0.78
        o.rect(g, x, y + size * 0.16, b, b, fill=GREEN if kind == "done" else "none",
               stroke=GREEN if kind == "done" else color, sw=1.6, r=0.04)
        if kind == "done":
            o.text(g, x + b * 0.14, y + size * 0.1, "✓", size * 0.8, "#ffffff", bold=True)
    else:
        o.text(g, x, y, kind, size, color, bold=True)


def _item(o: _Out, sid: str, it: dict, x: float, y: float, w: float, checklist: bool, depth: int = 0) -> float:
    g = f"item:{sid}:{it['id']}"
    status = it.get("status")
    typ = it.get("type") or ("action" if checklist else "idea")
    size = S_ITEM if depth == 0 else S_ITEM * 0.9
    ind = 0.4
    color = INK
    if checklist or typ == "action":
        mark, mcolor = ("done", GREEN) if status == "done" else ("box", INK)
        color = MUTED if status == "done" else INK
    elif status == "decided" or typ == "decision":
        mark, mcolor = "✓", GREEN
    elif status == "answered":
        mark, mcolor = "✓", BLUE
    elif status == "rejected":
        mark, mcolor = "×", MUTED
        color = MUTED
    else:
        glyph, mcolor = MARK.get(typ, MARK["idea"])
        mark = "dot" if glyph == "•" else glyph
    if depth:
        mark, mcolor = ("dot", MUTED) if mark not in ("box", "done") else (mark, mcolor)
    _mark(o, g, x, y, size, mark, mcolor)
    if status == "rejected":
        h = _paragraph(o, g, x + ind, y, w - ind, it["text"], size * 0.92, MUTED, strike=True)
    else:
        h = _tail(o, g, x + ind, y, w - ind, it["text"], size, color, it.get("owner") or "", NOTE)
    if it.get("note"):
        note_color = GREEN if status == "answered" else NOTE
        h += 0.03 + _paragraph(o, g, x + ind, y + h + 0.03, w - ind, it["note"], S_NOTE, note_color)
    h += size * 0.5
    for c in it.get("children", []):
        h += _item(o, sid, c, x + ind, y + h - size * 0.2, w - ind, checklist, depth + 1) - size * 0.2
    return h


def _list_zone(o, sec, x, y, w) -> float:
    h = 0.0
    items = sorted(sec["items"], key=lambda i: i.get("status") == "rejected")  # dropped ideas sink to the bottom
    for it in items:
        h += _item(o, sec["id"], it, x, y + h, w, sec["kind"] == "checklist")
    return h - S_ITEM * 0.5


def _text_zone(o, sec, x, y, w) -> float:
    h = 0.0
    for it in sec["items"]:
        rejected = it.get("status") == "rejected"
        h += _paragraph(o, f"item:{sec['id']}:{it['id']}", x, y + h, w, it["text"], S_TEXT,
                        MUTED if rejected else INK, strike=rejected)
        h += S_TEXT * 0.45
    return h - S_TEXT * 0.45


def _ranks(items: list[dict], links: list) -> dict[str, int]:
    """Longest-path layering (left to right); back edges of cycles are ignored."""
    ids = [i["id"] for i in items]
    order = {k: n for n, k in enumerate(ids)}
    rank = {k: 0 for k in ids}
    for _ in range(len(ids)):
        moved = False
        for a, b, *_ in links:
            if order[a] < order[b] and rank[b] < rank[a] + 1:
                rank[b] = rank[a] + 1
                moved = True
        if not moved:
            break
    return rank


def _flow_zone(o, sec, x, y, w) -> float:
    items = sec["items"]
    links = [l for l in sec.get("links", []) if l[0] != l[1]]
    rank = _ranks(items, links)
    n_ranks = max(rank.values()) + 1
    has_labels = any(l[2] for l in links if len(l) > 2)
    hgap, vgap = (1.05 if has_labels else 0.55), 0.4
    per_row = max(1, min(n_ranks, int((w + hgap) // (2.0 + hgap))))
    bw = (w - hgap * (per_row - 1)) / per_row
    by_rank: dict[int, list[dict]] = {}
    for it in items:
        by_rank.setdefault(rank[it["id"]], []).append(it)
    boxes: dict[str, tuple[float, float, float, float]] = {}
    cy = y
    for band_start in range(0, n_ranks, per_row):  # long pipelines wrap into bands
        band = range(band_start, min(n_ranks, band_start + per_row))
        col_h = {}
        for r in band:
            col = r - band_start
            bx = x + col * (bw + hgap)
            ty0 = cy
            for it in by_rank.get(r, []):
                lines = wrap(it["text"], bw - 0.32, S_BOX)
                bh = len(lines) * S_BOX * LH + 0.34
                g = f"item:{sec['id']}:{it['id']}"
                st = it.get("status")
                stroke = MUTED if st == "rejected" else (GREEN if st == "decided" else INK)
                o.rect(g, bx, ty0, bw, bh, fill=ZONE_FILL if st != "rejected" else BOARD_BG, stroke=stroke,
                       sw=1.6 if st != "decided" else 2.2, r=0.1, dash=st == "rejected")
                ty = ty0 + 0.17
                for i, ln in enumerate(lines):
                    tw = min(text_w(ln, S_BOX), bw - 0.32)
                    o.text(g, bx + (bw - tw) / 2, ty + i * S_BOX * LH, ln, S_BOX,
                           MUTED if st == "rejected" else INK, maxw=bw - 0.32)
                boxes[it["id"]] = (bx, ty0, bw, bh)
                ty0 += bh + vgap
            col_h[r] = ty0 - cy - vgap
        cy += max(col_h.values() or [0]) + vgap * 2.2
    for l in links:
        a, b = l[0], l[1]
        label = l[2] if len(l) > 2 else ""
        if a not in boxes or b not in boxes:
            continue
        ax, ay, aw, ah = boxes[a]
        bx, by, bw2, bh2 = boxes[b]
        g = f"link:{sec['id']}:{a}:{b}"
        if bx > ax + aw - 1e-6 and abs((by + bh2 / 2) - (ay + ah / 2)) < max(ah, bh2) * 3 and \
                abs(by - ay) < 0.01 + max(ah, bh2) * 3 and int(rank[a] // per_row) == int(rank[b] // per_row):
            p1, p2 = (ax + aw + 0.04, ay + ah / 2), (bx - 0.06, by + bh2 / 2)
        elif by > ay:
            p1, p2 = (ax + aw / 2, ay + ah + 0.04), (bx + bw2 / 2, by - 0.06)
        else:
            p1, p2 = (ax + aw / 2, ay - 0.04), (bx + bw2 / 2, by + bh2 + 0.06)
        o.line(g, *p1, *p2, color=NOTE, sw=1.6, arrow=True)
        span = abs(p2[0] - p1[0]) - 0.1
        lsize = S_NOTE * 0.88
        n = int(span / (lsize * CHAR))
        if label and n >= 4 and abs(p2[1] - p1[1]) < 0.6:
            label = label if len(label) <= n else label[: n - 1] + "…"
            lw = text_w(label, lsize)
            o.text(g, (p1[0] + p2[0]) / 2 - lw / 2, min(p1[1], p2[1]) - lsize * 1.5, label, lsize, NOTE)
    return cy - y - vgap * 2.2


def _table_zone(o, sec, x, y, w) -> float:
    cols = sec["columns"]
    size = S_ITEM * 0.92
    # columns sized by content (header and cells), never narrower than a short word
    want = [max([text_w(c, size)] + [text_w(r["cells"][i], size) for r in sec["rows"]]) for i, c in enumerate(cols)]
    want = [min(max(v, 1.1), w * 0.6) for v in want]
    lead = 0.3  # room for the ✓ / × marker
    scale = (w - lead) / sum(want)
    cw = [v * scale for v in want]
    cx = [x + lead + sum(cw[:i]) for i in range(len(cols))]
    g = f"columns:{sec['id']}"
    for i, c in enumerate(cols):
        o.text(g, cx[i], y, c, S_NOTE, NOTE, bold=True, maxw=cw[i] - 0.14)
    hy = y + S_NOTE * LH + 0.06
    o.line(g, x, hy, x + w, hy, color=FAINT, sw=1.4)
    cy = hy + 0.14
    rows = sorted(sec["rows"], key=lambda r: {"decided": 0, "rejected": 2}.get(r.get("status"), 1))
    for r in rows:
        g = f"item:{sec['id']}:{r['id']}"
        st = r.get("status")
        cells = [wrap(c, cw[i] - 0.16, size) for i, c in enumerate(r["cells"])]
        rh = max(len(c) for c in cells) * size * LH + 0.06
        if st == "decided":
            o.rect(g, x - 0.1, cy - 0.08, w + 0.2, rh + 0.06, fill="#eef7f1", stroke="#eef7f1", sw=0.5, r=0.06)
            o.text(g, x, cy, "✓", size, GREEN, bold=True)
        elif st == "rejected":
            o.text(g, x, cy, "×", size, MUTED, bold=True)
        for i, lines in enumerate(cells):
            for j, ln in enumerate(lines):
                color = MUTED if st == "rejected" else (GREEN if st == "decided" and i == 0 else INK)
                o.text(g, cx[i], cy + j * size * LH, ln, size, color, bold=(i == 0 and st != "rejected"),
                       maxw=cw[i] - 0.14)
        cy += rh + 0.04
        o.line(g, x, cy, x + w, cy, color=FAINT, sw=1)
        cy += 0.14
    return cy - y - 0.14


ZONES = {"list": _list_zone, "checklist": _list_zone, "text": _text_zone, "flow": _flow_zone, "table": _table_zone}


def _span(sec: dict) -> int:
    if sec["kind"] == "flow":
        return 3 if len(sec["items"]) > 4 else 2
    if sec["kind"] == "table":
        return 3 if len(sec["columns"]) > 3 else 2
    return 1


def layout_board(board: dict, cols: int = COLS) -> dict:
    """Lay the board out in `cols` columns (3 for a screen or video, 1 for a phone)."""
    o = _Out()
    width = MARGIN * 2 + cols * COL_W + (cols - 1) * GAP
    tw = width - 2 * MARGIN
    _paragraph(o, "title", MARGIN, MARGIN, tw, board.get("title", ""), S_TITLE, INK, bold=True)
    th = len(wrap(board.get("title", ""), tw, S_TITLE)) * S_TITLE * LH
    if board.get("subtitle"):
        th += 0.04 + _paragraph(o, "subtitle", MARGIN, MARGIN + th + 0.04, tw, board["subtitle"], S_SUB, NOTE)
    top = MARGIN + th + 0.5
    o.line("title", MARGIN, top - 0.26, width - MARGIN, top - 0.26, color=FAINT, sw=1.6)

    heights = [top] * cols
    for sec in board.get("sections", []):
        span = min(_span(sec), cols)
        best = min(range(cols - span + 1), key=lambda c: (max(heights[c:c + span]), c))
        x = MARGIN + best * (COL_W + GAP)
        y = max(heights[best:best + span])
        w = span * COL_W + (span - 1) * GAP
        inner_x, inner_w = x + PAD, w - 2 * PAD
        head_lines = wrap(sec["title"], inner_w - 0.3, S_HEAD)
        head_h = len(head_lines) * S_HEAD * LH + 0.2
        body = _Out()
        bh = ZONES[sec["kind"]](body, sec, inner_x, y + PAD + head_h, inner_w)
        h = PAD + head_h + bh + PAD
        g = f"section:{sec['id']}"
        o.rect(g, x, y, w, h, fill=ZONE_FILL, stroke=ZONE_STROKE, sw=1.2, r=0.16)
        tone = zone_tone(sec)
        o.rect(g, inner_x, y + PAD + 0.04, 0.09, S_HEAD * 0.95, fill=tone, stroke=tone, sw=0.5, r=0.045)
        for i, ln in enumerate(head_lines):
            o.text(g, inner_x + 0.24, y + PAD + i * S_HEAD * LH, ln, S_HEAD, INK, bold=True, maxw=inner_w - 0.3)
        o.prims += body.prims
        for c in range(best, best + span):
            heights[c] = y + h + GAP
    height = max(max(heights) - GAP + MARGIN, top + 2)
    return {"w": round(width, 3), "h": round(height, 3), "bg": BOARD_BG, "prims": o.prims}


def layout_svg(layout: dict, scale: float = 100.0, font: str = "-apple-system, 'Helvetica Neue', Inter, sans-serif") -> str:
    """Standalone SVG of a laid-out board (same drawing as the viewers)."""
    from html import escape

    def n(v: float) -> int:
        return round(v * scale)

    dash, arrow = ' stroke-dasharray="15 10"', ' marker-end="url(#arrow)"'  # (no backslashes in f-strings: py3.10)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n(layout["w"])} {n(layout["h"])}" '
           f'width="{n(layout["w"]) // 2}" height="{n(layout["h"]) // 2}" font-family="{escape(font)}">',
           f'<rect width="100%" height="100%" fill="{layout["bg"]}"/>',
           '<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" '
           'orient="auto-start-reverse"><path d="M0,0L10,5L0,10z" fill="context-stroke"/></marker></defs>']
    for p in layout["prims"]:
        if p["t"] == "text":
            fit = ""  # wrapping already keeps lines inside their box; never stretch from an estimate
            out.append(f'<text x="{n(p["x"])}" y="{n(p["y"] + p["size"] * 0.92)}" font-size="{n(p["size"])}" '
                       f'fill="{p["color"]}" font-weight="{700 if p.get("bold") else 400}" '
                       f'font-style="{"italic" if p.get("italic") else "normal"}"{fit}>{escape(p["text"])}</text>')
        elif p["t"] == "rect":
            out.append(f'<rect x="{n(p["x"])}" y="{n(p["y"])}" width="{n(p["w"])}" height="{n(p["h"])}" rx="{n(p["r"])}" '
                       f'fill="{p["fill"]}" stroke="{p["stroke"]}" stroke-width="{n(p["sw"] * 0.03)}"'
                       f'{dash if p.get("dash") else ""}/>')
        else:
            out.append(f'<line x1="{n(p["x1"])}" y1="{n(p["y1"])}" x2="{n(p["x2"])}" y2="{n(p["y2"])}" stroke="{p["color"]}" '
                       f'stroke-width="{n(p["sw"] * 0.03)}"{arrow if p.get("arrow") else ""}'
                       f'{dash if p.get("dash") else ""}/>')
    out.append("</svg>")
    return "\n".join(out)
