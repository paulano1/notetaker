"""Manim rendering of whiteboard steps.

Each history step becomes
  clips/step_NNNN.mp4   the edit from the previous board to this one: zones
                        grow, items are written in, answered questions get
                        their answer, dropped ideas get struck through
  frames/step_NNNN.png  the board after the step (the last frame of the clip)

It draws the same display list as the browser (see layout.py). Primitives are
grouped by key, so a group that exists in both steps is transformed in place
instead of redrawn.

Run as a worker so Manim's global config stays out of the live process:
    python -m notetaker.manim_board <session_dir> <step_index> [quality]
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

QUALITY = {"low_quality": (1280, 15), "medium_quality": (1920, 30), "high_quality": (2560, 60)}
EM_AT_48 = 0.689  # height of one em, in Manim units, for Text(font_size=48) with DejaVu/Inter
FONT = "DejaVu Sans"


def _build(layout: dict, W: float, H: float):
    """Display list -> {group key: VGroup} in draw order."""
    import numpy as np
    from manim import (BOLD, ITALIC, NORMAL, Arrow, DashedVMobject, Line, RoundedRectangle, Text, VGroup)

    def P(x, y):
        return np.array([x - W / 2, H / 2 - y, 0.0])

    groups: dict[str, VGroup] = {}
    for p in layout["prims"]:
        t = p["t"]
        if t == "text":
            fs = 48 * p["size"] / EM_AT_48
            mob = Text("|" + p["text"], font=FONT, font_size=fs, color=p["color"],
                       weight=BOLD if p["bold"] else NORMAL, slant=ITALIC if p["italic"] else NORMAL)
            bar = mob[0]
            # anchor on the "|" strut so every line shares a baseline regardless of its glyphs
            mob.shift(P(p["x"], p["y"] + p["size"] * 0.08) - np.array([bar.get_left()[0], bar.get_top()[1], 0]))
            gap = mob[1].get_left()[0] - bar.get_right()[0] if len(mob) > 1 else 0
            mob.remove(bar)
            mob.shift([-(bar.width + gap), 0, 0])
            if p.get("maxw") and mob.width > p["maxw"]:
                mob.stretch_to_fit_width(p["maxw"], about_edge=np.array([-1, 0, 0]))
        elif t == "rect":
            mob = RoundedRectangle(width=p["w"], height=p["h"], corner_radius=min(p["r"], p["h"] / 2.5),
                                   stroke_color=p["stroke"], stroke_width=p["sw"] * 2.2,
                                   fill_color=p["fill"] if p["fill"] != "none" else "#ffffff",
                                   fill_opacity=0 if p["fill"] == "none" else 1)
            mob.move_to(P(p["x"] + p["w"] / 2, p["y"] + p["h"] / 2))
            if p["dash"]:
                mob = DashedVMobject(mob, num_dashes=40)
        else:
            a, b = P(p["x1"], p["y1"]), P(p["x2"], p["y2"])
            if p["arrow"]:
                mob = Arrow(a, b, buff=0.04, color=p["color"], stroke_width=p["sw"] * 2.2,
                            max_tip_length_to_length_ratio=0.5, tip_length=0.2)
            else:
                mob = Line(a, b, color=p["color"], stroke_width=p["sw"] * 2.2)
            if p["dash"]:
                mob = DashedVMobject(mob)
        groups.setdefault(p["g"], VGroup()).add(mob)
    return groups


def _scene_class():
    from manim import (Circumscribe, Create, FadeIn, FadeOut, LaggedStart, Scene, Transform, Write, UP)

    class BoardScene(Scene):
        def __init__(self, prev: dict | None, cur: dict, **kw):
            self.prev, self.cur = prev, cur
            super().__init__(**kw)

        def construct(self):
            cur = self.cur["layout"]
            W, H = cur["w"], cur["h"]
            prev = self.prev["layout"] if self.prev else {"prims": []}
            old = _build(prev, W, H)
            new = _build(cur, W, H)
            old_p = {g: [p for p in prev["prims"] if p["g"] == g] for g in old}
            new_p = {g: [p for p in cur["prims"] if p["g"] == g] for g in new}
            status_keys = set(self.cur["diff"].get("status", []))

            for g, m in old.items():
                self.add(m)

            moves, removed, added, highlight = [], [], [], []
            for g, m in old.items():
                if g not in new:
                    removed.append(FadeOut(m))
                elif old_p[g] != new_p[g]:
                    moves.append(Transform(m, new[g]))
                    if g in status_keys:
                        highlight.append(m)
            for g, m in new.items():
                if g not in old:
                    added.append(m)

            if removed or moves:
                self.play(*removed, *moves, run_time=1.0)
            if added:
                anims = []
                for m in added:
                    key = next(g for g, mm in new.items() if mm is m)
                    if key.startswith(("section:", "title", "subtitle")):
                        anims.append(FadeIn(m, shift=UP * 0.1))
                    elif key.startswith("link:"):
                        anims.append(Create(m))
                    else:
                        anims.append(Write(m) if len(m) <= 30 else FadeIn(m))
                self.play(LaggedStart(*anims, lag_ratio=0.15), run_time=min(3.0, 0.6 + 0.25 * len(anims)))
            for m in highlight[:4]:
                self.play(Circumscribe(m, color="#f59f00", buff=0.08, time_width=0.6), run_time=0.6)
            self.wait(0.4)

    return BoardScene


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
    W, H = cur["layout"]["w"], cur["layout"]["h"]
    px_w, fps = QUALITY.get(quality, QUALITY["low_quality"])
    px_h = int(px_w * H / W) // 2 * 2
    with tempconfig({"media_dir": str(media), "output_file": name, "write_to_movie": True,
                     "disable_caching": True, "verbosity": "ERROR", "progress_bar": "none",
                     "background_color": cur["layout"]["bg"], "pixel_width": px_w, "pixel_height": px_h,
                     "frame_rate": fps, "frame_width": W, "frame_height": H}):
        _scene_class()(prev, cur).render()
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
