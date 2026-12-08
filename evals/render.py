"""Render boards to PNG (via headless Chrome) for visual review.

    python -m evals.render runs/x/meeting_en_dev_005/result.json out.png [--cols 1]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from notetaker.layout import layout_board, layout_svg

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def render(board: dict, out: Path, cols: int = 3, width: int = 1400) -> Path:
    lay = layout_board(board, cols=cols)
    svg = layout_svg(lay)
    h = int(width * lay["h"] / lay["w"])
    with tempfile.TemporaryDirectory() as d:
        page = Path(d) / "b.html"
        page.write_text(f'<html><body style="margin:0;background:{lay["bg"]}">'
                        f'<div style="width:{width}px">{svg.replace("<svg ", "<svg style=\'width:100%;height:auto\' ", 1)}'
                        f'</div></body></html>')
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--screenshot={out}",
                        f"--window-size={width},{h}", page.as_uri()], capture_output=True, timeout=60)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("result", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--cols", type=int, default=3)
    ap.add_argument("--width", type=int, default=1400)
    a = ap.parse_args()
    data = json.loads(a.result.read_text())
    board = data.get("board") or data["history"][-1]["board"]
    print(render(board, a.out, a.cols, a.width))
