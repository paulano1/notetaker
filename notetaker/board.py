"""The whiteboard as a structured document, plus its append-only history.

A well-kept whiteboard has structure: a title, a few labelled zones, and the
right *shape* for each zone. Bullets for ideas, a checklist with owners for
actions, boxes and arrows when someone explains a process, a table when
options are compared. It is also *edited*: questions get answered, ideas get
crossed out, duplicates get merged, phrasing gets tightened.

So the agent does not emit "add node" events. Each step it returns the whole
revised board (see `normalize`), and we keep every revision. The diff between
revisions drives the animation and the change log.
"""

from __future__ import annotations

import copy
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

SECTION_KINDS = ("text", "list", "checklist", "flow", "table")
ITEM_TYPES = ("idea", "question", "decision", "action", "risk", "fact")
STATUSES = ("open", "answered", "decided", "rejected", "done")

LIMITS = {"sections": 9, "items": 12, "children": 5, "flow": 9, "rows": 7, "cols": 4,
          "text": 90, "note": 70, "title": 40, "cell": 60}


def slugify(text: str, n: int = 32) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return s[:n].strip("-") or "x"


def empty_board(title: str = "Untitled discussion") -> dict:
    return {"title": title, "subtitle": "", "sections": []}


# --------------------------------------------------------------------------
# normalisation: whatever the agent returns becomes a well-formed board
# --------------------------------------------------------------------------
def _clip(v, n: int) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def normalize(raw: dict, prev: dict | None = None) -> dict:
    """Validate and clamp an agent-produced board. Never raises on bad content.

    Ids are kept stable: an item without an id, or with a new id but the same
    text as an item on the previous board, inherits the old id, so the
    renderer can animate it as an edit instead of a delete+add.
    """
    prev = prev or empty_board()
    old_ids: dict[str, str] = {}  # (section, text) -> id
    for s in prev.get("sections", []):
        for it in _all_items(s):
            old_ids[(s["id"], it["text"].lower())] = it["id"]
            old_ids[("*", it["text"].lower())] = it["id"]

    out = {
        "title": _clip(raw.get("title") or prev.get("title") or "Untitled discussion", 60),
        "subtitle": _clip(raw.get("subtitle") or prev.get("subtitle") or "", 90),
        "sections": [],
    }
    seen_sections: set[str] = set()
    for rs in (raw.get("sections") or [])[: LIMITS["sections"]]:
        if not isinstance(rs, dict):
            continue
        title = _clip(rs.get("title"), LIMITS["title"])
        if not title:
            continue
        kind = rs.get("kind") if rs.get("kind") in SECTION_KINDS else "list"
        sid = slugify(rs.get("id") or title)
        while sid in seen_sections:
            sid += "-2"
        seen_sections.add(sid)
        sec: dict = {"id": sid, "title": title, "kind": kind}
        used: set[str] = set()

        def item(ri, depth=0):
            if isinstance(ri, str):
                ri = {"text": ri}
            if not isinstance(ri, dict):
                return None
            text = _clip(ri.get("text") or ri.get("label"), LIMITS["text"])
            if not text:
                return None
            iid = slugify(ri.get("id") or "") if ri.get("id") else None
            key_old = old_ids.get((sid, text.lower())) or old_ids.get(("*", text.lower()))
            if key_old and (iid is None or iid not in _ids(prev)):
                iid = key_old
            iid = iid or slugify(text, 24)
            while iid in used:
                iid += "-2"
            used.add(iid)
            it = {"id": iid, "text": text}
            if ri.get("type") in ITEM_TYPES:
                it["type"] = ri["type"]
            if ri.get("status") in STATUSES:
                it["status"] = ri["status"]
            for k, n in (("note", LIMITS["note"]), ("owner", 24), ("speaker", 24)):
                if ri.get(k):
                    it[k] = _clip(ri[k], n)
            if depth == 0 and kind in ("list", "checklist") and ri.get("children"):
                kids = [item(c, 1) for c in ri["children"][: LIMITS["children"]]]
                kids = [k for k in kids if k]
                if kids:
                    it["children"] = kids
            return it

        if kind == "table":
            cols = [_clip(c, 24) for c in (rs.get("columns") or [])][: LIMITS["cols"]]
            if len(cols) < 2:
                cols = ["Option", "Notes"]
            rows = []
            for rr in (rs.get("rows") or [])[: LIMITS["rows"]]:
                cells = rr.get("cells") if isinstance(rr, dict) else rr
                if not isinstance(cells, list) or not cells:
                    continue
                cells = [_clip(c, LIMITS["cell"]) for c in cells][: len(cols)]
                cells += [""] * (len(cols) - len(cells))
                rid = slugify((rr.get("id") if isinstance(rr, dict) else None) or cells[0], 24)
                while rid in used:
                    rid += "-2"
                used.add(rid)
                row = {"id": rid, "cells": cells}
                if isinstance(rr, dict) and rr.get("status") in STATUSES:
                    row["status"] = rr["status"]
                rows.append(row)
            sec.update(columns=cols, rows=rows)
            if not rows:
                continue
        else:
            limit = LIMITS["flow"] if kind == "flow" else LIMITS["items"]
            items = [item(ri) for ri in (rs.get("items") or [])[:limit]]
            sec["items"] = [i for i in items if i]
            if not sec["items"]:
                continue
            if kind == "flow":
                ids = {i["id"] for i in sec["items"]}
                links = []
                for l in rs.get("links") or []:
                    if isinstance(l, dict):
                        l = [l.get("from") or l.get("src"), l.get("to") or l.get("dst"), l.get("label")]
                    if isinstance(l, (list, tuple)) and len(l) >= 2:
                        a, b = slugify(l[0] or ""), slugify(l[1] or "")
                        if a in ids and b in ids and a != b:
                            links.append([a, b, _clip(l[2], 20) if len(l) > 2 and l[2] else ""])
                if not links:  # default: a straight pipeline in listed order
                    seq = [i["id"] for i in sec["items"]]
                    links = [[a, b, ""] for a, b in zip(seq, seq[1:])]
                sec["links"] = links
        out["sections"].append(sec)
    return out


def _all_items(sec: dict):
    for it in sec.get("items", []):
        yield it
        yield from it.get("children", [])
    for r in sec.get("rows", []):
        yield {"id": r["id"], "text": " | ".join(r["cells"])}


def _ids(board: dict) -> set[str]:
    return {it["id"] for s in board.get("sections", []) for it in _all_items(s)}


# --------------------------------------------------------------------------
# diff
# --------------------------------------------------------------------------
def _flat(board: dict) -> dict[str, dict]:
    out = {}
    for s in board.get("sections", []):
        out[f"section:{s['id']}"] = {"title": s["title"], "kind": s["kind"]}
        for it in s.get("items", []):
            out[f"item:{s['id']}:{it['id']}"] = {k: v for k, v in it.items() if k != "children"}
            for c in it.get("children", []):
                out[f"item:{s['id']}:{c['id']}"] = c
        for r in s.get("rows", []):
            out[f"item:{s['id']}:{r['id']}"] = r
        if s.get("links"):
            out[f"links:{s['id']}"] = {"links": s["links"]}
        if s.get("columns"):
            out[f"columns:{s['id']}"] = {"columns": s["columns"]}
    return out


def diff(old: dict, new: dict) -> dict:
    a, b = _flat(old), _flat(new)
    added = [k for k in b if k not in a]
    removed = [k for k in a if k not in b]
    changed = [k for k in b if k in a and a[k] != b[k]]
    status = [k for k in changed if a[k].get("status") != b[k].get("status")]
    return {"added": added, "removed": removed, "changed": changed, "status": status}


def describe_diff(old: dict, new: dict, d: dict) -> list[str]:
    """Human-readable change log lines (used in Obsidian and the viewer)."""
    a, b = _flat(old), _flat(new)
    lines = []
    for k in d["added"]:
        if k.startswith("section:"):
            lines.append(f"new zone **{b[k]['title']}**")
        elif k.startswith("item:"):
            lines.append(f"added “{b[k].get('text') or ' | '.join(b[k].get('cells', []))}”")
    for k in d["changed"]:
        if not k.startswith("item:"):
            continue
        t = b[k].get("text") or " | ".join(b[k].get("cells", []))
        if k in d["status"]:
            lines.append(f"{b[k].get('status', 'reopened')}: “{t}”")
        elif a[k].get("text") != b[k].get("text"):
            lines.append(f"reworded “{a[k].get('text')}” → “{t}”")
        else:
            lines.append(f"updated “{t}”")
    for k in d["removed"]:
        if k.startswith("item:"):
            lines.append(f"removed “{a[k].get('text') or ' | '.join(a[k].get('cells', []))}”")
        elif k.startswith("section:"):
            lines.append(f"removed zone **{a[k]['title']}**")
    return lines


# --------------------------------------------------------------------------
# history
# --------------------------------------------------------------------------
@dataclass
class Step:
    index: int
    ts: float
    summary: str
    transcript: list[dict]
    board: dict
    diff: dict
    changes: list[str]
    layout: dict


@dataclass
class Board:
    current: dict = field(default_factory=empty_board)
    history: list[Step] = field(default_factory=list)

    def commit(self, raw: dict, *, summary: str = "", transcript: list[dict] | None = None) -> Step:
        from .layout import layout_board

        new = normalize(raw, self.current)
        d = diff(self.current, new)
        step = Step(index=len(self.history), ts=time.time(), summary=summary, transcript=transcript or [],
                    board=new, diff=d, changes=describe_diff(self.current, new, d), layout=layout_board(new))
        self.current = new
        self.history.append(step)
        return step

    @property
    def changed(self) -> bool:
        return bool(self.history) and any(self.history[-1].diff.values())

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 2, "history": [asdict(s) for s in self.history]}))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Board":
        data = json.loads(path.read_text())
        b = cls()
        if data.get("version") != 2:
            raise ValueError(f"{path} was written by an older notetaker; start a new session")
        b.history = [Step(**s) for s in data["history"]]
        if b.history:
            b.current = copy.deepcopy(b.history[-1].board)
        return b
