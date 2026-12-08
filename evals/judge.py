"""Score boards against human minutes.

    python -m evals.judge runs/baseline            # grades every meeting in a run, writes scores.json

1. Answer key (cached per meeting): Claude merges all human minutes of a meeting into key points
   and counts how many minute-takers recorded each one; points from 2+ takers weigh more.
2. Grading: a second call sees the key, the final board and the transcript, and returns per-point
   coverage, unsupported claims and 1-5 ratings for the "walk in late" test, wording and structure.
3. Style metrics are computed directly from the board (no model): words per item, side notes,
   duplicates, zones, items.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from notetaker.agents import extract_json
from notetaker.obsidian import board_markdown

from . import dataset

CLAUDE = ["claude", "-p", "--output-format", "text"]

KEY_PROMPT = """You are building an answer key to evaluate a live whiteboard of a meeting.
Below are {n} sets of minutes of the SAME meeting, written independently by different people.

Merge them into the key points a good whiteboard of this meeting must show. Keep each point short and
concrete (max ~15 words). For each point, count in how many of the {n} minutes it appears ("support").
Skip logistics like call links, greetings, or who joined late unless they mattered.

Return ONLY JSON:
{{"purpose": "one line: what the meeting was about",
  "points": [{{"kind": "decision|action|topic|issue|question", "text": "...", "owner": "name or null", "support": 1}}]}}

{minutes}
"""

GRADE_PROMPT = """You are grading a whiteboard that an AI facilitator kept during a meeting. A person who walks in
late should understand from the board, in 30 seconds, what the meeting is about, what was decided, what is
still open, and who does what.

ANSWER KEY (from human minutes; "support" = how many of the human minute-takers recorded it):
{key}

THE BOARD (as markdown):
{board}

TRANSCRIPT (for checking facts):
{transcript}

Grade strictly. Return ONLY JSON:
{{"coverage": [{{"i": <index into answer key points>, "score": 1 | 0.5 | 0}}],
  "unsupported": ["board statements that are wrong or not supported by the transcript"],
  "glance": <1-5: can a latecomer get purpose, decisions, open issues and owners in 30 seconds?>,
  "wording": <1-5: reads like a skilled human facilitator's board (terse, concrete, plain words)
              rather than AI prose, filler, buzzwords or generic phrasing>,
  "structure": <1-5: zones fit this meeting, nothing duplicated, right shapes (checklist, table, flow)>,
  "worst": "the single most damaging problem of this board, one sentence",
  "fix": "the single change that would most improve it, one sentence"}}
"""


def _claude(prompt: str, timeout: float = 600) -> dict:
    for attempt in range(3):
        p = subprocess.run(CLAUDE, input=prompt, capture_output=True, text=True, timeout=timeout)
        try:
            if p.returncode == 0:
                return extract_json(p.stdout)
        except ValueError:
            pass
    raise RuntimeError(f"judge failed: {p.stderr[-300:] or p.stdout[-300:]}")


def answer_key(m: dataset.Meeting) -> dict:
    path = dataset.CACHE / "keys" / f"{m.id}.json"
    if path.exists():
        return json.loads(path.read_text())
    mins = "\n\n".join(f"=== MINUTES {i + 1} ===\n{t[:12000]}" for i, t in enumerate(m.minutes))
    key = _claude(KEY_PROMPT.format(n=len(m.minutes), minutes=mins))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(key, indent=1))
    return key


def style(board: dict) -> dict:
    items, notes, words, texts = 0, 0, [], []
    for sec in board.get("sections", []):
        rows = sec.get("items", []) + [{"text": " | ".join(r.get("cells", []))} for r in sec.get("rows", [])]
        stack = list(rows)
        while stack:
            it = stack.pop()
            items += 1
            words.append(len(it.get("text", "").split()))
            texts.append(re.sub(r"\W+", " ", it.get("text", "").lower()).strip())
            if it.get("note"):
                notes += 1
            stack += it.get("children", [])
    dup = 0
    for i, a in enumerate(texts):
        sa = set(a.split())
        for b in texts[i + 1:]:
            sb = set(b.split())
            if sa and sb and len(sa & sb) / max(1, min(len(sa), len(sb))) > 0.8 and min(len(sa), len(sb)) >= 3:
                dup += 1
    words.sort()
    return {"zones": len(board.get("sections", [])), "items": items,
            "words_median": words[len(words) // 2] if words else 0,
            "words_p90": words[int(len(words) * 0.9)] if words else 0,
            "notes_share": round(notes / items, 2) if items else 0, "near_duplicates": dup,
            "title_words": len(board.get("title", "").split())}


def grade(m: dataset.Meeting, board: dict) -> dict:
    key = answer_key(m)
    pts = key["points"]
    keytxt = "\n".join(f"[{i}] ({p['kind']}, support {p.get('support', 1)}) {p['text']}"
                       + (f" — owner: {p['owner']}" if p.get("owner") else "") for i, p in enumerate(pts))
    transcript = "\n".join(f"{u['speaker']}: {u['text']}" for u in m.utterances)
    g = _claude(GRADE_PROMPT.format(key=f"Purpose: {key.get('purpose', '')}\n{keytxt}",
                                    board=board_markdown(board, m.id, 0), transcript=transcript[:60000]))
    cov = {c["i"]: float(c["score"]) for c in g.get("coverage", []) if isinstance(c.get("i"), int)}
    w = [max(1, int(p.get("support", 1))) for p in pts]
    weighted = sum(wi * cov.get(i, 0) for i, wi in enumerate(w)) / max(1, sum(w))
    core = [i for i, p in enumerate(pts) if p["kind"] in ("decision", "action")]
    core_cov = sum(cov.get(i, 0) for i in core) / max(1, len(core))
    return {"meeting": m.id, "coverage": round(weighted, 3), "decisions_actions": round(core_cov, 3),
            "unsupported": len(g.get("unsupported", [])), "glance": g.get("glance"), "wording": g.get("wording"),
            "structure": g.get("structure"), "worst": g.get("worst"), "fix": g.get("fix"),
            "unsupported_list": g.get("unsupported", []), **style(board)}


def summarize(rows: list[dict]) -> dict:
    keys = ["coverage", "decisions_actions", "unsupported", "glance", "wording", "structure", "zones", "items",
            "words_median", "notes_share", "near_duplicates"]
    avg = {k: round(sum(float(r[k] or 0) for r in rows) / len(rows), 3) for k in keys}
    # one headline number: content (coverage, core items, precision) and craft (glance, wording, structure)
    craft = (avg["glance"] + avg["wording"] + avg["structure"]) / 15
    precision = max(0.0, 1 - avg["unsupported"] / 6)
    avg["score"] = round(100 * (0.35 * avg["coverage"] + 0.2 * avg["decisions_actions"] + 0.1 * precision + 0.35 * craft), 1)
    return avg


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--parallel", type=int, default=4)
    a = ap.parse_args()
    results = [json.loads(p.read_text()) for p in sorted(a.run.glob("*/result.json"))]

    def one(r):
        return grade(dataset.load(r["meeting"]), r["board"])

    with ThreadPoolExecutor(a.parallel) as ex:
        rows = list(ex.map(one, results))
    out = {"summary": summarize(rows), "meetings": rows}
    (a.run / "scores.json").write_text(json.dumps(out, indent=1))
    for r in rows:
        print(f"{r['meeting']}: cov {r['coverage']:.2f} core {r['decisions_actions']:.2f} unsup {r['unsupported']} "
              f"glance {r['glance']} wording {r['wording']} structure {r['structure']} | zones {r['zones']} items "
              f"{r['items']} words~{r['words_median']} notes {r['notes_share']} dups {r['near_duplicates']}\n   worst: {r['worst']}",
              file=sys.stderr)
    print(json.dumps(out["summary"]), file=sys.stderr)


if __name__ == "__main__":
    main()
