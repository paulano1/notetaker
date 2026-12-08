"""Idea board: a growing graph of ideas with an append-only history of snapshots.

The agent never edits the board directly. It returns a list of *ops*
(add_node, link, update_node, focus) which are validated and applied here, so
a confused model can't corrupt state. Every applied batch becomes a new step
in the history, which is what the viewer and the Manim renderer navigate.
"""

from __future__ import annotations

import copy
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

KINDS = ("topic", "idea", "question", "decision", "action", "risk")
RELATIONS = ("expands", "supports", "contradicts", "answers", "leads_to", "relates")


@dataclass
class Node:
    id: str
    label: str
    kind: str = "idea"
    speaker: str | None = None
    detail: str = ""
    born: int = 0          # step index where the node first appeared
    updated: int = 0       # last step that touched it
    x: float = 0.0         # stable layout position (board units)
    y: float = 0.0


@dataclass
class Edge:
    src: str
    dst: str
    relation: str = "relates"
    born: int = 0


@dataclass
class Step:
    index: int
    ts: float
    summary: str
    transcript: list[dict]            # utterances that produced this step
    ops: list[dict]                   # ops actually applied
    focus: str | None
    nodes: list[dict]
    edges: list[dict]


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:48] or "node"


@dataclass
class Board:
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    history: list[Step] = field(default_factory=list)
    focus: str | None = None

    # ------------------------------------------------------------------ ops
    def apply(self, ops: list[dict], *, summary: str = "", transcript: list[dict] | None = None) -> Step:
        """Validate + apply ops, record a new history step and return it."""
        step_idx = len(self.history)
        applied: list[dict] = []
        alias: dict[str, str] = {}  # agent-chosen id -> real id

        def resolve(ref: str | None) -> str | None:
            if not ref:
                return None
            ref = alias.get(ref, ref)
            if ref in self.nodes:
                return ref
            slug = slugify(ref)
            if slug in self.nodes:
                return slug
            for n in self.nodes.values():  # allow referencing by label
                if n.label.lower() == str(ref).lower():
                    return n.id
            return None

        for raw in ops or []:
            if not isinstance(raw, dict):
                continue
            op = raw.get("op")
            if op == "add_node":
                label = str(raw.get("label") or "").strip()
                if not label:
                    continue
                existing = resolve(raw.get("id")) or resolve(label)
                if existing:  # dedupe: treat as update
                    alias[str(raw.get("id") or label)] = existing
                    n = self.nodes[existing]
                    if raw.get("detail"):
                        n.detail = str(raw["detail"])
                        n.updated = step_idx
                    parent = resolve(raw.get("parent"))
                    if parent and parent != existing:
                        self._link(parent, existing, raw.get("relation", "expands"), step_idx, applied)
                    continue
                nid = self._unique_id(str(raw.get("id") or label))
                alias[str(raw.get("id") or label)] = nid
                kind = raw.get("kind") if raw.get("kind") in KINDS else "idea"
                parent = resolve(raw.get("parent"))
                node = Node(id=nid, label=label[:80], kind=kind, speaker=raw.get("speaker"),
                            detail=str(raw.get("detail") or ""), born=step_idx, updated=step_idx)
                node.x, node.y = self._place(parent)
                self.nodes[nid] = node
                applied.append({"op": "add_node", "id": nid, "label": node.label, "kind": kind,
                                "parent": parent, "speaker": node.speaker})
                if parent:
                    self._link(parent, nid, raw.get("relation", "expands"), step_idx, applied)
            elif op == "link":
                a, b = resolve(raw.get("src")), resolve(raw.get("dst"))
                if a and b and a != b:
                    self._link(a, b, raw.get("relation", "relates"), step_idx, applied)
            elif op == "update_node":
                nid = resolve(raw.get("id"))
                if not nid:
                    continue
                n = self.nodes[nid]
                changed = {}
                if raw.get("label"):
                    n.label = changed["label"] = str(raw["label"])[:80]
                if raw.get("kind") in KINDS:
                    n.kind = changed["kind"] = raw["kind"]
                if raw.get("detail"):
                    n.detail = changed["detail"] = str(raw["detail"])
                if changed:
                    n.updated = step_idx
                    applied.append({"op": "update_node", "id": nid, **changed})
            elif op == "focus":
                nid = resolve(raw.get("id"))
                if nid:
                    self.focus = nid
                    applied.append({"op": "focus", "id": nid})

        if not any(a["op"] == "focus" for a in applied):
            added = [a["id"] for a in applied if a["op"] == "add_node"]
            if added:
                self.focus = added[-1]

        step = Step(
            index=step_idx,
            ts=time.time(),
            summary=summary,
            transcript=transcript or [],
            ops=applied,
            focus=self.focus,
            nodes=[asdict(n) for n in self.nodes.values()],
            edges=[asdict(e) for e in self.edges],
        )
        self.history.append(step)
        return step

    def _link(self, a: str, b: str, relation: str | None, step_idx: int, applied: list[dict]) -> None:
        rel = relation if relation in RELATIONS else "relates"
        if any(e.src == a and e.dst == b for e in self.edges):
            return
        self.edges.append(Edge(a, b, rel, step_idx))
        applied.append({"op": "link", "src": a, "dst": b, "relation": rel})

    def _unique_id(self, base: str) -> str:
        nid = slugify(base)
        i = 2
        while nid in self.nodes:
            nid = f"{slugify(base)}-{i}"
            i += 1
        return nid

    # --------------------------------------------------------------- layout
    # Sticky notes are ~3.4 x 1.3 board units; keep that much room around each.
    NOTE_W, NOTE_H = 4.0, 2.0

    def _place(self, parent: str | None) -> tuple[float, float]:
        """Pick a stable position for a new node.

        Positions never change once assigned so the board reads like a real
        whiteboard: things stay where they were written. Children orbit their
        parent (biased away from the centre); roots go on an outward spiral.
        """
        pts = [(n.x, n.y) for n in self.nodes.values()]

        def clearance(p):  # >= 1.0 means no overlap with any existing note
            return min((max(abs(p[0] - q[0]) / self.NOTE_W, abs(p[1] - q[1]) / self.NOTE_H) for q in pts),
                       default=1e9)

        if not self.nodes:
            return (0.0, 0.0)
        if parent:
            px, py = self.nodes[parent].x, self.nodes[parent].y
            base = math.atan2(py, px) if (px or py) else math.pi / 2
            for r in (1.0, 1.4, 1.9, 2.5, 3.2):
                best, best_score = None, -1e9
                for k in range(24):
                    off = (k + 1) // 2 * (math.pi / 12) * (1 if k % 2 else -1)
                    ang = base + off
                    cand = (px + r * self.NOTE_W * math.cos(ang), py + r * self.NOTE_H * 1.1 * math.sin(ang))
                    score = min(clearance(cand), 1.3) - abs(off) * 0.05
                    if score > best_score:
                        best, best_score = cand, score
                if clearance(best) >= 1.0:
                    return best
            return best
        i = 1
        while True:
            ang = i * 2.399963  # golden angle
            r = 1.6 * math.sqrt(i)
            cand = (r * self.NOTE_W * math.cos(ang), r * self.NOTE_H * 1.2 * math.sin(ang))
            if clearance(cand) >= 1.4 or i > 400:
                return cand
            i += 1

    # ------------------------------------------------------------- summaries
    def outline(self, max_nodes: int = 60) -> str:
        """Compact textual view of the board, fed back to the agent as context."""
        if not self.nodes:
            return "(board is empty)"
        lines = []
        for n in list(self.nodes.values())[-max_nodes:]:
            lines.append(f"- [{n.id}] ({n.kind}) {n.label}" + (f" — {n.speaker}" if n.speaker else ""))
        for e in self.edges[-max_nodes:]:
            lines.append(f"  {e.src} --{e.relation}--> {e.dst}")
        if self.focus:
            lines.append(f"current focus: {self.focus}")
        return "\n".join(lines)

    # ----------------------------------------------------------- persistence
    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"focus": self.focus, "history": [asdict(s) for s in self.history]}, indent=1))
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Board":
        data = json.loads(path.read_text())
        b = cls()
        b.history = [Step(**s) for s in data.get("history", [])]
        if b.history:
            last = b.history[-1]
            b.nodes = {n["id"]: Node(**n) for n in last.nodes}
            b.edges = [Edge(**e) for e in last.edges]
            b.focus = last.focus
        return b

    def snapshot(self, index: int) -> Step:
        return copy.deepcopy(self.history[index])
