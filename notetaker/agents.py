"""Agent backends: keep the whiteboard the way a great facilitator would.

The point of this project is to reuse agents you *already* have on your
machine instead of shipping a model. Each backend is just a command line that
receives a prompt (on stdin or as an argument) and prints text containing one
JSON object: the revised board. Presets cover Claude Code, Codex, Gemini CLI
and Ollama; anything else works through a command template.

`heuristic` needs nothing installed. It sorts sentences into zones by keyword
and exists for tests and offline demos, not for real meetings.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass

PROMPT = """You are the facilitator keeping the whiteboard during a live conversation. You stand at the board
while people talk and keep it the way an excellent, very organised facilitator would. Someone who walks in
halfway should understand in 30 seconds what this is about, what has been settled, what is still open, and
who is doing what.

How a great board is kept:
- A clear TITLE that names what the discussion is actually about (rename it as that becomes clearer), and a
  SUBTITLE with who is talking and the purpose.
- A few labelled ZONES, not a pile of notes: usually 4–6, named for THIS conversation ("Pilot results",
  "Pricing options"), plus "Decisions" and "Next steps" once anything is decided or assigned. Merge thin
  zones; a zone with one item usually belongs inside another.
- Choose the zone's SHAPE to match the content:
    text      – one or two sentences, e.g. the goal or problem statement
    list      – grouped points; use children for sub-points under a parent point
    checklist – next steps / action items, each with an owner when known
    flow      – only when someone walks through a real process or sequence: boxes + arrows
    table     – only when options are compared along the same criteria (columns = criteria)
- Write the way a person writes on a whiteboard, in the speakers' own vocabulary: 3–8 plain words per item,
  concrete nouns and numbers ("Spend cap per account", "Churn 3.1% → 4.4%"). No marketing or consultant
  words (leverage, robust, streamline, key insight, deep dive, holistic), no "X said", no full sentences
  ending in a period, no emoji.
- Say each thing ONCE on the whole board. A decision lives in Decisions (mark it "decided"), not also as an
  idea elsewhere; an action lives in Next steps only.
- Notes are rare: only the answer to a question, or the reason something was dropped, in ≤8 words.
  Children are for genuine sub-points (at most 3–4); otherwise leave them out.
- EDIT, don't just append: merge duplicates, tighten wording, move things to the right zone, and promote
  points as the talk moves on. When a question gets answered, set status "answered" and put the answer in
  "note". When something is agreed, mark it "decided". When an idea is dropped or overruled, keep it but set
  status "rejected" so the board shows it was considered. When an action is reported finished, set "done".
- Keep zone names truthful: "Open questions" holds only questions that are still open.
- Keep it scannable: at most 8 items per zone and ~35 items on the whole board. As the meeting grows,
  compress older detail (fold finished threads into one line) rather than adding more.
- Keep existing ids for things that are still on the board, and keep zone order stable unless reorganising
  clearly helps. New ids are short kebab-case.
- Ignore small talk. If nothing board-worthy was said, return the board unchanged.

Return ONLY one JSON object (no prose, no code fences) with this shape:
{{
  "summary": "one sentence: what just happened in the conversation",
  "notes": "markdown worth adding to the meeting notes for this moment (may be empty)",
  "board": {{
    "title": "...", "subtitle": "...",
    "sections": [
      {{"id": "goal", "title": "Goal", "kind": "text", "items": [{{"id": "g", "text": "..."}}]}},
      {{"id": "ideas", "title": "...", "kind": "list", "items": [
          {{"id": "...", "text": "...", "type": "idea|question|risk|fact|decision",
           "status": "open|answered|decided|rejected", "note": "optional short answer/reason",
           "children": [{{"id": "...", "text": "..."}}]}}]}},
      {{"id": "next", "title": "Next steps", "kind": "checklist", "items": [
          {{"id": "...", "text": "...", "owner": "Name", "status": "open|done"}}]}},
      {{"id": "pipeline", "title": "...", "kind": "flow",
       "items": [{{"id": "a", "text": "..."}}, {{"id": "b", "text": "..."}}],
       "links": [["a", "b", "optional label"]]}},
      {{"id": "options", "title": "...", "kind": "table", "columns": ["Option", "Pros", "Cons"],
       "rows": [{{"id": "...", "cells": ["...", "...", "..."], "status": "decided|rejected|open"}}]}}
    ]
  }}
}}

{preread}CURRENT BOARD (JSON):
{board}

EARLIER CONVERSATION (context only, already reflected on the board):
{context}

NEW CONVERSATION (update the board for this):
{transcript}
"""

# name -> (argv template, send prompt via stdin?)
PRESETS: dict[str, tuple[str, bool]] = {
    "claude": ("claude -p --output-format text", True),
    "codex": ("codex exec --skip-git-repo-check -", True),
    "gemini": ("gemini -p {prompt}", False),
    "ollama": ("ollama run {model}", True),
}


@dataclass
class AgentResult:
    board: dict
    summary: str = ""
    notes: str = ""
    raw: str = ""


def _lines(utts: list[dict]) -> str:
    return "\n".join(f"{u.get('speaker') or '?'}: {u['text']}" for u in utts) or "(none)"


PREREAD_LIMIT = 16000  # characters of pre-read material per prompt


def format_preread(docs: list[dict] | None) -> str:
    """Pre-read documents (agenda, brief, spec…) as background for the facilitator."""
    if not docs:
        return ""
    budget = PREREAD_LIMIT // len(docs)
    parts = []
    for d in docs:
        text = d.get("text", "").strip()
        if len(text) > budget:
            text = text[:budget].rsplit(" ", 1)[0] + " […]"
        parts.append(f"--- {d.get('title') or 'document'} ---\n{text}")
    return ("PRE-READ (shared before the meeting; background only). Use it to name things exactly as the documents\n"
            "do, to recognise agenda items, and to link discussion to them. Do NOT copy it onto the board: only what\n"
            "the conversation actually covers goes on the board. If there is an agenda, it may shape the zones.\n"
            + "\n".join(parts) + "\n\n")


WRAPUP = """THE MEETING HAS ENDED. This is the final tidy-up of the board, done with the full transcript below
(the board was kept live, from short stretches of conversation, so things said in passing may be missing).
Check the whole meeting and fix the board:
- Every decision or agreement reached (including ones made inside someone's update) is in a "Decisions" zone,
  marked "decided", said once.
- Every commitment ("I'll…", "X will…", "can you…" that was accepted) is in "Next steps" with its owner and
  any deadline, exactly as said. Nothing finished is left open; nothing open is marked done.
- Problems still unsolved at the end are visible as risks or open questions; questions answered later are
  marked "answered".
- The title and subtitle say what the meeting was and its main outcome.
- Then tighten: merge duplicates, fold minor detail, drop chatter, keep the wording plain. Do not add
  anything that was not said.
"""

FINAL_CHARS = 120000  # transcript characters sent to the tidy-up pass (the end of the meeting is kept)


def build_prompt(board: dict, transcript: list[dict], context: list[dict] | None = None,
                 preread: list[dict] | None = None, final: bool = False) -> str:
    lines = _lines(transcript)
    if final and len(lines) > FINAL_CHARS:
        lines = "[…]\n" + lines[-FINAL_CHARS:].split("\n", 1)[-1]
    text = PROMPT.format(board=json.dumps(board, ensure_ascii=False), context=_lines(context or []),
                         transcript=lines, preread=format_preread(preread))
    if final:
        text = text.replace("{}CURRENT BOARD (JSON):".format(format_preread(preread)),
                            WRAPUP + "\n" + format_preread(preread) + "CURRENT BOARD (JSON):", 1)
        text = text.replace("EARLIER CONVERSATION (context only, already reflected on the board):\n(none)\n\n", "")
        text = text.replace("NEW CONVERSATION (update the board for this):", "FULL MEETING TRANSCRIPT:")
    return text


def extract_json(text: str) -> dict:
    """Pull the largest well-formed JSON object out of arbitrary model output."""
    text = re.sub(r"```(?:json)?", "", text)
    best = None
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start:i + 1])
                        if isinstance(obj, dict) and (best is None or i + 1 - start > best[0]):
                            best = (i + 1 - start, obj)
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", start + 1)
    if best is None:
        raise ValueError("no JSON object in agent output")
    return best[1]


def parse_result(text: str) -> AgentResult:
    data = extract_json(text)
    board = data.get("board") if isinstance(data.get("board"), dict) else (data if "sections" in data else None)
    if board is None:
        raise ValueError("agent output has no 'board'")
    return AgentResult(board, str(data.get("summary") or ""), str(data.get("notes") or ""), text)


class Agent:
    name = "agent"

    def run(self, board: dict, transcript: list[dict], context: list[dict] | None = None,
            preread: list[dict] | None = None, final: bool = False) -> AgentResult:
        raise NotImplementedError


class CommandAgent(Agent):
    def __init__(self, command: str, stdin: bool = True, model: str = "llama3.1", timeout: float = 240.0,
                 name: str = "command"):
        self.command, self.stdin, self.model, self.timeout, self.name = command, stdin, model, timeout, name

    def available(self) -> bool:
        return shutil.which(shlex.split(self.command)[0]) is not None

    def run(self, board: dict, transcript: list[dict], context: list[dict] | None = None,
            preread: list[dict] | None = None, final: bool = False) -> AgentResult:
        prompt = build_prompt(board, transcript, context, preread, final)
        argv = [a.replace("{model}", self.model) for a in shlex.split(self.command)]
        argv = [prompt if a == "{prompt}" else a for a in argv]
        proc = subprocess.run(argv, input=prompt if self.stdin else None, capture_output=True, text=True,
                              timeout=self.timeout * (3 if final else 1))
        if proc.returncode != 0:
            raise RuntimeError(f"{self.name} exited {proc.returncode}: {proc.stderr.strip()[:400]}")
        return parse_result(proc.stdout)


class HeuristicAgent(Agent):
    """Keyword sorter: puts each sentence in a standard zone. Offline fallback only."""

    name = "heuristic"
    CUES = [
        (re.compile(r"\b(decided|agree[d]?|let'?s go with|we'?ll go with|settled)\b", re.I), "decisions"),
        (re.compile(r"\b(i'?ll|todo|need to|action|follow up|next step|will (?:do|write|build|send))\b", re.I), "next"),
        (re.compile(r"\b(risk|concern|worry|problem)\b", re.I), "risks"),
        (re.compile(r"\?\s*$|^(how|what|why|should|could|can|do|does|is|are)\b", re.I), "questions"),
    ]
    ZONES = {"ideas": ("Ideas", "list"), "questions": ("Open questions", "list"), "decisions": ("Decisions", "list"),
             "next": ("Next steps", "checklist"), "risks": ("Risks", "list")}
    TYPES = {"ideas": "idea", "questions": "question", "decisions": "decision", "risks": "risk"}
    FILLER = re.compile(r"^(so|well|ok(ay)?|and|but|i think|maybe|we should|we could|what if|how about|"
                        r"let'?s go with|let'?s|i'?ll|one (risk|concern) is( that)?|i worry about|we decided( that)?)\s+",
                        re.I)

    def run(self, board: dict, transcript: list[dict], context: list[dict] | None = None,
            preread: list[dict] | None = None, final: bool = False) -> AgentResult:
        if final:  # nothing to tidy without a language model
            return AgentResult(board=json.loads(json.dumps(board)), summary="")
        b = json.loads(json.dumps(board))
        secs = {s["id"]: s for s in b.get("sections", [])}
        if not b.get("sections") and transcript:
            b["title"] = self._short(transcript[0]["text"], 8)
        speakers = {u.get("speaker") for u in (context or []) + transcript if u.get("speaker")}
        if speakers:
            b["subtitle"] = " · ".join(sorted(speakers))
        added = []
        for u in transcript:
            text = u["text"].strip()
            if len(text.split()) < 4:
                continue
            zone = next((z for rx, z in self.CUES if rx.search(text)), "ideas")
            if zone not in secs:
                title, kind = self.ZONES[zone]
                secs[zone] = {"id": zone, "title": title, "kind": kind, "items": []}
                b.setdefault("sections", []).append(secs[zone])
            item = {"text": self._short(text)}
            if zone in self.TYPES:
                item["type"] = self.TYPES[zone]
            if zone == "next" and u.get("speaker"):
                item["owner"] = u["speaker"]
            if zone == "decisions":
                item["status"] = "decided"
                q = next((i for i in secs.get("questions", {}).get("items", []) if i.get("status") != "answered"), None)
                if q:
                    q["status"], q["note"] = "answered", item["text"]
            secs[zone]["items"].append(item)
            added.append(item["text"])
        order = ["ideas", "questions", "decisions", "risks", "next"]
        b["sections"] = sorted(b.get("sections", []), key=lambda s: order.index(s["id"]) if s["id"] in order else 99)
        return AgentResult(b, "; ".join(added)[:200], "\n".join(f"- {a}" for a in added))

    def _short(self, text: str, n: int = 9) -> str:
        t = text.strip().rstrip(".!")
        for _ in range(3):
            t = self.FILLER.sub("", t)
        words = t.split()
        t = " ".join(words[:n]) + ("…" if len(words) > n else "")
        return t[:1].upper() + t[1:]


def harnesses(custom: dict | None = None) -> dict[str, tuple[str, bool]]:
    """Built-in presets plus harnesses from config.json → "agents", e.g.
    {"devin": {"cmd": "devin -p {prompt}"}} or {"mine": {"cmd": "my-agent --json", "stdin": true}}.
    A harness is any command that takes the prompt (stdin, or {prompt} as an argument) and prints the board JSON."""
    out = dict(PRESETS)
    for name, spec in (custom or {}).items():
        cmd = spec if isinstance(spec, str) else spec.get("cmd")
        if cmd:
            stdin = "{prompt}" not in cmd if isinstance(spec, str) else spec.get("stdin", "{prompt}" not in cmd)
            out[name] = (cmd, bool(stdin))
    return out


def available_harnesses(custom: dict | None = None) -> list[dict]:
    rows = [{"name": n, "command": c, "available": CommandAgent(c, stdin=s).available()}
            for n, (c, s) in harnesses(custom).items()]
    return rows + [{"name": "heuristic", "command": "(built in, offline keyword sorter)", "available": True}]


def make_agent(name: str, command: str | None = None, model: str = "llama3.1", timeout: float = 240.0,
               custom: dict | None = None) -> Agent:
    if name == "heuristic":
        return HeuristicAgent()
    if command:
        return CommandAgent(command, stdin="{prompt}" not in command, model=model, timeout=timeout, name=name)
    presets = harnesses(custom)
    if name in presets:
        cmd, stdin = presets[name]
        return CommandAgent(cmd, stdin=stdin, model=model, timeout=timeout, name=name)
    if name in PRESETS:
        cmd, stdin = PRESETS[name]
        return CommandAgent(cmd, stdin=stdin, model=model, timeout=timeout, name=name)
    if name == "auto":
        for preset in PRESETS:
            a = make_agent(preset, model=model, timeout=timeout)
            if isinstance(a, CommandAgent) and a.available():
                return a
        return HeuristicAgent()
    raise ValueError(f"unknown agent '{name}' (use {', '.join([*presets, 'auto', 'heuristic'])} or --agent-cmd)")
