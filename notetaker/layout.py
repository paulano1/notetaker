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

COLS, COL_W, GAP, MARGIN = 3, 6.4, 0.55, 0.7
PAD = 0.32               # inside a zone
CHAR = 0.55              # average glyph width, in em
LH = 1.32                # line height, in em
S_ITEM, S_HEAD, S_TEXT, S_NOTE, S_BOX = 0.27, 0.36, 0.31, 0.23, 0.24

INK = "#1f2933"
MUTED = "#9aa5b1"
BLUE = "#1a56db"
GREEN = "#057a55"
RED = "#c81e1e"
ORANGE = "#b45309"
PURPLE = "#6c2bd9"
ZONE_FILL = "#ffffff"
ZONE_STROKE = "#d8dee6"
BOARD_BG = "#f4f1ea"

MARK = {  # item type -> (glyph, colour)
    "idea": ("•", INK), "fact": ("–", INK), "question": ("?", BLUE), "risk": ("!", ORANGE),
    "decision": ("✓", GREEN), "action": ("☐", RED),
}


def wrap(text: str, width: float, size: float) -> list[str]:
    n = max(6, int(width / (size * CHAR)))
    return textwrap.wrap(text, n, break_long_words=True, break_on_hyphens=False) or [""]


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


# ------------------------------------------------------------------ zones
def _paragraph(o: _Out, g, x, y, w, text, size, color=INK, strike=False, bold=False, italic=False) -> float:
    lines = wrap(text, w, size)
    for i, ln in enumerate(lines):
        ty = y + i * size * LH
        o.text(g, x, ty, ln, size, color, bold=bold, italic=italic, maxw=w)
        if strike:
            o.line(g, x - 0.05, ty + size * 0.55, x + min(w, len(ln) * size * CHAR) + 0.05, ty + size * 0.55,
                   color=MUTED, sw=2)
    return len(lines) * size * LH


def _item(o: _Out, sid: str, it: dict, x: float, y: float, w: float, checklist: bool, depth: int = 0) -> float:
    g = f"item:{sid}:{it['id']}"
    status = it.get("status")
    typ = it.get("type") or ("action" if checklist else "idea")
    glyph, color = MARK.get(typ, MARK["idea"])
    if checklist or typ == "action":
        glyph, color = ("☑", GREEN) if status == "done" else ("☐", RED)
    if status == "decided":
        glyph, color = "✓", GREEN
    if status == "answered":
        glyph, color = "✓", BLUE
    if status == "rejected":
        glyph, color = "✗", MUTED
    size = S_ITEM if depth == 0 else S_ITEM * 0.9
    ind = 0.38
    o.text(g, x, y, glyph, size, color, bold=True)
    text = it["text"]
    if it.get("owner"):
        text += f"  — {it['owner']}"
    txt_color = MUTED if status == "rejected" else (GREEN if status == "decided" else INK)
    h = _paragraph(o, g, x + ind, y, w - ind, text, size, txt_color, strike=status in ("rejected", "done"),
                   bold=status == "decided")
    if it.get("note"):
        h += _paragraph(o, g, x + ind, y + h, w - ind, "→ " + it["note"], S_NOTE,
                        BLUE if typ == "question" else PURPLE, italic=True)
    h += size * 0.35
    for c in it.get("children", []):
        h += _item(o, sid, c, x + ind, y + h, w - ind, checklist, depth + 1)
    return h


def _list_zone(o, sec, x, y, w) -> float:
    h = 0.0
    for it in sec["items"]:
        h += _item(o, sec["id"], it, x, y + h, w, sec["kind"] == "checklist")
    return h


def _text_zone(o, sec, x, y, w) -> float:
    h = 0.0
    for it in sec["items"]:
        h += _paragraph(o, f"item:{sec['id']}:{it['id']}", x, y + h, w, it["text"], S_TEXT,
                        MUTED if it.get("status") == "rejected" else INK, strike=it.get("status") == "rejected")
        h += S_TEXT * 0.4
    return h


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
    hgap, vgap = (1.1 if has_labels else 0.6), 0.45
    per_row = max(1, min(n_ranks, int((w + hgap) // (2.1 + hgap))))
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
                lines = wrap(it["text"], bw - 0.3, S_BOX)
                bh = len(lines) * S_BOX * LH + 0.3
                g = f"item:{sec['id']}:{it['id']}"
                st = it.get("status")
                stroke = MUTED if st == "rejected" else (GREEN if st == "decided" else BLUE)
                o.rect(g, bx, ty0, bw, bh, fill="#eef4ff" if st != "rejected" else "#f3f4f6", stroke=stroke, sw=2,
                       dash=st == "rejected")
                ty = ty0 + 0.15
                for i, ln in enumerate(lines):
                    tw = min(len(ln) * S_BOX * CHAR, bw - 0.3)
                    o.text(g, bx + (bw - tw) / 2, ty + i * S_BOX * LH, ln, S_BOX,
                           MUTED if st == "rejected" else INK, maxw=bw - 0.3)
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
            p1, p2 = (ax + aw, ay + ah / 2), (bx, by + bh2 / 2)
        elif by > ay:
            p1, p2 = (ax + aw / 2, ay + ah), (bx + bw2 / 2, by)
        else:
            p1, p2 = (ax + aw / 2, ay), (bx + bw2 / 2, by + bh2)
        o.line(g, *p1, *p2, color=INK, sw=2, arrow=True)
        span = abs(p2[0] - p1[0]) - 0.1
        n = int(span / (S_NOTE * 0.85 * CHAR))
        if label and n >= 4 and abs(p2[1] - p1[1]) < 0.6:
            label = label if len(label) <= n else label[: n - 1] + "…"
            lw = len(label) * S_NOTE * 0.85 * CHAR
            o.text(g, (p1[0] + p2[0]) / 2 - lw / 2, min(p1[1], p2[1]) - S_NOTE * 1.45, label, S_NOTE * 0.85,
                   PURPLE, italic=True)
    return cy - y - vgap * 2.2


def _table_zone(o, sec, x, y, w) -> float:
    cols = sec["columns"]
    cw = w / len(cols)
    g = f"columns:{sec['id']}"
    for i, c in enumerate(cols):
        o.text(g, x + i * cw + 0.08, y, c, S_ITEM, BLUE, bold=True, maxw=cw - 0.16)
    hy = y + S_ITEM * LH + 0.08
    o.line(g, x, hy, x + w, hy, color=INK, sw=1.5)
    cy = hy + 0.12
    for r in sec["rows"]:
        g = f"item:{sec['id']}:{r['id']}"
        st = r.get("status")
        cells = [wrap(c, cw - 0.2, S_ITEM * 0.92) for c in r["cells"]]
        rh = max(len(c) for c in cells) * S_ITEM * 0.92 * LH + 0.14
        if st == "decided":
            o.rect(g, x - 0.06, cy - 0.06, w + 0.12, rh, fill="#e3f7ee", stroke=GREEN, sw=1.5, r=0.06)
        for i, lines in enumerate(cells):
            for j, ln in enumerate(lines):
                color = MUTED if st == "rejected" else (GREEN if st == "decided" and i == 0 else INK)
                o.text(g, x + i * cw + 0.08, cy + j * S_ITEM * 0.92 * LH, ln, S_ITEM * 0.92, color,
                       bold=(i == 0), maxw=cw - 0.16)
        if st == "rejected":
            o.line(g, x, cy + rh / 2 - 0.08, x + w, cy + rh / 2 - 0.08, color=MUTED, sw=2)
        cy += rh
        o.line(g, x, cy - 0.04, x + w, cy - 0.04, color=ZONE_STROKE, sw=1)
        cy += 0.08
    for i in range(1, len(cols)):
        o.line(f"columns:{sec['id']}", x + i * cw - 0.02, y, x + i * cw - 0.02, cy - 0.1, color=ZONE_STROKE, sw=1)
    return cy - y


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
    _paragraph(o, "title", MARGIN, MARGIN, width - 2 * MARGIN, board.get("title", ""), 0.62, INK, bold=True)
    th = len(wrap(board.get("title", ""), width - 2 * MARGIN, 0.62)) * 0.62 * LH
    if board.get("subtitle"):
        th += _paragraph(o, "subtitle", MARGIN, MARGIN + th, width - 2 * MARGIN, board["subtitle"], 0.28, MUTED)
    top = MARGIN + th + 0.45
    o.line("title", MARGIN, top - 0.22, width - MARGIN, top - 0.22, color=INK, sw=2.5)

    heights = [top] * cols
    for sec in board.get("sections", []):
        span = min(_span(sec), cols)
        best = min(range(cols - span + 1), key=lambda c: (max(heights[c:c + span]), c))
        x = MARGIN + best * (COL_W + GAP)
        y = max(heights[best:best + span])
        w = span * COL_W + (span - 1) * GAP
        inner_x, inner_w = x + PAD, w - 2 * PAD
        head_h = S_HEAD * LH + 0.18
        body = _Out()
        bh = ZONES[sec["kind"]](body, sec, inner_x, y + PAD + head_h, inner_w)
        h = PAD + head_h + bh + PAD
        g = f"section:{sec['id']}"
        o.rect(g, x, y, w, h, fill=ZONE_FILL, stroke=ZONE_STROKE, sw=1.2, r=0.14)
        o.text(g, inner_x, y + PAD, sec["title"].upper(), S_HEAD * 0.78, BLUE, bold=True, maxw=inner_w)
        o.line(g, inner_x, y + PAD + head_h - 0.12, inner_x + inner_w, y + PAD + head_h - 0.12, color=BLUE, sw=1.2)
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
            fit = (f' textLength="{n(p["maxw"])}" lengthAdjust="spacingAndGlyphs"'
                   if p.get("maxw") and len(p["text"]) * p["size"] * 0.55 > p["maxw"] else "")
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
