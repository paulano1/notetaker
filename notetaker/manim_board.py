"""Manim rendering of board steps.

Each history step is rendered to
  frames/step_NNNN.png  – the board as it stands after the step (what the viewer
                          scrubs through), and
  clips/step_NNNN.mp4   – a short transition from the previous step: the camera
                          glides to fit the board while new sticky notes and
                          arrows are drawn in.

Run as a worker so Manim's global config and memory stay out of the live
process:  python -m notetaker.manim_board <session_dir> <step_index> [quality]
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

KIND_COLORS = {
    "topic": "#4C6EF5",
    "idea": "#FFD43B",
    "question": "#74C0FC",
    "decision": "#69DB7C",
    "action": "#FFA94D",
    "risk": "#FF8787",
}
REL_COLORS = {
    "expands": "#495057",
    "supports": "#2B8A3E",
    "contradicts": "#C92A2A",
    "answers": "#1971C2",
    "leads_to": "#5F3DC4",
    "relates": "#868E96",
}
BG = "#F8F6F1"
INK = "#212529"


def bounds(nodes: list[dict], pad: float = 2.2) -> tuple[float, float, float, float]:
    if not nodes:
        return (0.0, 0.0, 14.2, 8.0)
    xs = [n["x"] for n in nodes]
    ys = [n["y"] for n in nodes]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    w = max(max(xs) - min(xs) + 2 * pad + 2, 14.2)
    h = max(max(ys) - min(ys) + 2 * pad, 8.0)
    w = max(w, h * 16 / 9)  # keep 16:9
    return (cx, cy, w, w * 9 / 16)


def _build_scene_class():
    from manim import (LEFT, UP, Arrow, Circumscribe, Create, DashedVMobject, GrowFromCenter, LaggedStart,
                       MovingCameraScene, RoundedRectangle, Text, VGroup)

    class BoardScene(MovingCameraScene):
        def __init__(self, prev: dict | None, cur: dict, **kw):
            self.prev, self.cur = prev, cur
            super().__init__(**kw)

        def sticky(self, n: dict, focus: bool) -> VGroup:
            label = textwrap.fill(n["label"], 20)
            txt = Text(label, font_size=22, color=INK, line_spacing=0.8)
            w = max(txt.width + 0.5, 2.2)
            h = max(txt.height + 0.4, 0.8)
            box = RoundedRectangle(width=w, height=h, corner_radius=0.12, fill_color=KIND_COLORS.get(n["kind"], "#FFD43B"),
                                   fill_opacity=0.95, stroke_color=INK if focus else "#495057",
                                   stroke_width=5 if focus else 1.5)
            tag = Text(n["kind"].upper() + (f" · {n['speaker']}" if n.get("speaker") else ""), font_size=14, color="#343A40")
            tag.next_to(box, UP, buff=0.06).align_to(box, LEFT)
            g = VGroup(box, txt, tag)
            g.move_to([n["x"], n["y"], 0])
            g.box = box
            return g

        def arrow(self, e: dict, mobs: dict):
            a, b = mobs[e["src"]].box, mobs[e["dst"]].box
            ar = Arrow(a.get_center(), b.get_center(), buff=0, stroke_width=3, tip_length=0.22,
                       color=REL_COLORS.get(e["relation"], "#868E96"))
            # trim to box borders
            start = _border_point(a, b.get_center())
            end = _border_point(b, a.get_center())
            ar.put_start_and_end_on(start, end)
            return DashedVMobject(ar, num_dashes=18) if e["relation"] == "contradicts" else ar

        def construct(self):
            self.camera.background_color = BG
            cur, prev = self.cur, self.prev or {"nodes": [], "edges": []}
            old_ids = {n["id"] for n in prev["nodes"]}
            old_edges = {(e["src"], e["dst"]) for e in prev["edges"]}
            focus = cur.get("focus")

            mobs = {n["id"]: self.sticky(n, n["id"] == focus) for n in cur["nodes"]}
            arrows = {(e["src"], e["dst"]): self.arrow(e, mobs) for e in cur["edges"]
                      if e["src"] in mobs and e["dst"] in mobs}

            # Start from the previous board, camera on the previous framing.
            frame = self.camera.frame
            pcx, pcy, pw, _ = bounds([n for n in cur["nodes"] if n["id"] in old_ids])
            frame.set(width=pw).move_to([pcx, pcy, 0])
            for k, ar in arrows.items():
                if k in old_edges:
                    self.add(ar)
            for nid, m in mobs.items():
                if nid in old_ids:
                    self.add(m)

            new_nodes = [m for nid, m in mobs.items() if nid not in old_ids]
            new_arrows = [ar for k, ar in arrows.items() if k not in old_edges]
            cx, cy, w, _ = bounds(cur["nodes"])
            anims = [frame.animate.set(width=w).move_to([cx, cy, 0])]
            if new_nodes:
                anims.append(LaggedStart(*[GrowFromCenter(m) for m in new_nodes], lag_ratio=0.25))
            self.play(*anims, run_time=1.2)
            if new_arrows:
                self.play(LaggedStart(*[Create(a) for a in new_arrows], lag_ratio=0.2), run_time=0.8)
            if focus in mobs:
                self.play(Circumscribe(mobs[focus].box, color=INK, buff=0.12), run_time=0.8)
            self.wait(0.3)

    return BoardScene


def _border_point(box, toward):
    """Point where the segment from box centre to `toward` leaves the box."""
    import numpy as np
    c = box.get_center()
    d = np.array(toward) - c
    if not d[0] and not d[1]:
        return c
    hw, hh = box.width / 2, box.height / 2
    t = min(hw / abs(d[0]) if d[0] else 1e9, hh / abs(d[1]) if d[1] else 1e9)
    return c + d * min(t, 1.0)


def render_step(session_dir: Path, index: int, quality: str = "low_quality") -> dict:
    from manim import tempconfig

    data = json.loads((session_dir / "board.json").read_text())
    hist = data["history"]
    cur = hist[index]
    prev = hist[index - 1] if index > 0 else None
    frames, clips = session_dir / "frames", session_dir / "clips"
    frames.mkdir(parents=True, exist_ok=True)
    clips.mkdir(parents=True, exist_ok=True)
    media = session_dir / ".manim"
    name = f"step_{index:04d}"
    BoardScene = _build_scene_class()
    with tempconfig({"quality": quality, "media_dir": str(media), "output_file": name,
                     "write_to_movie": True, "disable_caching": True,
                     "verbosity": "ERROR", "progress_bar": "none", "background_color": BG}):
        BoardScene(prev, cur).render()
    out = {"index": index}
    movies = sorted(media.rglob(f"{name}.mp4"), key=lambda p: p.stat().st_mtime)
    if movies:
        clip = clips / f"{name}.mp4"
        shutil.move(str(movies[-1]), clip)
        out["clip"] = f"clips/{name}.mp4"
        frame = frames / f"{name}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-sseof", "-0.5", "-i", str(clip),
                        "-update", "1", str(frame)], check=False)
        if frame.exists():
            out["frame"] = f"frames/{name}.png"
    return out


if __name__ == "__main__":
    sd, idx = Path(sys.argv[1]), int(sys.argv[2])
    q = sys.argv[3] if len(sys.argv) > 3 else "low_quality"
    print(json.dumps(render_step(sd, idx, q)))
