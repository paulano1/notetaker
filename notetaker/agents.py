"""Agent backends: turn a chunk of conversation into board ops.

The point of this project is to reuse agents you *already* have on your
machine instead of shipping a model. Each backend is just a command line that
receives a prompt (on stdin or as an argument) and prints text containing one
JSON object. Built-in presets cover Claude Code, Codex, Gemini CLI and Ollama;
anything else can be configured with a command template.

`heuristic` needs nothing installed and is used for tests / offline demos.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass

from .board import KINDS, RELATIONS

PROMPT = """You are the scribe for a live whiteboard. Two or more people are talking through ideas.
Read the NEW TRANSCRIPT and update the idea board. Capture ideas, questions, decisions, action items and risks,
and how they connect. Be terse: labels are at most 6 words, written like whiteboard sticky notes.
Reuse existing node ids when the conversation returns to something already on the board; do not duplicate.
Skip small talk. If nothing new was said, return empty ops.

Reply with ONLY one JSON object, no prose, no code fences:
{{
  "summary": "one sentence describing what just happened in the conversation",
  "notes": "markdown bullet points worth keeping in the meeting notes (may be empty)",
  "ops": [
    {{"op": "add_node", "id": "short-kebab-id", "label": "Sticky note text", "kind": "<{kinds}>",
      "speaker": "who said it or null", "parent": "existing-or-new-id or null", "relation": "<{relations}>",
      "detail": "one optional sentence of context"}},
    {{"op": "link", "src": "id", "dst": "id", "relation": "<{relations}>"}},
    {{"op": "update_node", "id": "id", "label": "new text", "kind": "decision"}},
    {{"op": "focus", "id": "id the conversation is currently on"}}
  ]
}}

CURRENT BOARD:
{board}

NEW TRANSCRIPT:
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
    summary: str
    notes: str
    ops: list[dict]
    raw: str = ""


def build_prompt(board_outline: str, transcript: list[dict]) -> str:
    lines = "\n".join(f"{u.get('speaker') or '?'}: {u['text']}" for u in transcript)
    return PROMPT.format(kinds="|".join(KINDS), relations="|".join(RELATIONS), board=board_outline, transcript=lines)


def extract_json(text: str) -> dict:
    """Pull the first well-formed JSON object out of arbitrary model output."""
    text = re.sub(r"```(?:json)?", "", text)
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
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", start + 1)
    raise ValueError("no JSON object in agent output")


class Agent:
    name = "agent"

    def run(self, board_outline: str, transcript: list[dict]) -> AgentResult:
        raise NotImplementedError


class CommandAgent(Agent):
    def __init__(self, command: str, stdin: bool = True, model: str = "llama3.1", timeout: float = 180.0, name: str = "command"):
        self.command, self.stdin, self.model, self.timeout, self.name = command, stdin, model, timeout, name

    def available(self) -> bool:
        return shutil.which(shlex.split(self.command)[0]) is not None

    def run(self, board_outline: str, transcript: list[dict]) -> AgentResult:
        prompt = build_prompt(board_outline, transcript)
        argv = [a.replace("{model}", self.model) for a in shlex.split(self.command)]
        argv = [prompt if a == "{prompt}" else a for a in argv]
        proc = subprocess.run(
            argv,
            input=prompt if self.stdin else None,
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{self.name} exited {proc.returncode}: {proc.stderr.strip()[:400]}")
        data = extract_json(proc.stdout)
        ops = data.get("ops") if isinstance(data.get("ops"), list) else []
        return AgentResult(str(data.get("summary") or ""), str(data.get("notes") or ""), ops, proc.stdout)


class HeuristicAgent(Agent):
    """Keyword-based fallback. Crude, but deterministic and dependency-free."""

    name = "heuristic"
    CUES = [
        (re.compile(r"\b(let'?s|we will|we'll|decided|agree[d]?|go with)\b", re.I), "decision"),
        (re.compile(r"\?\s*$|\b(how|what|why|should we|could we)\b", re.I), "question"),
        (re.compile(r"\b(todo|need to|i'?ll|action|follow up|next step)\b", re.I), "action"),
        (re.compile(r"\b(risk|concern|worry|problem|but what if)\b", re.I), "risk"),
        (re.compile(r"\b(what if|idea|maybe|we could|how about|imagine)\b", re.I), "idea"),
    ]
    STOP = set("a an the to of and or but we i you it is are be this that so just like really maybe could would should "
               "let's lets what if how about idea need will i'll we'll can do with for on in at as about think".split())

    def __init__(self) -> None:
        self.last_by_kind: dict[str, str] = {}

    def run(self, board_outline: str, transcript: list[dict]) -> AgentResult:
        ops: list[dict] = []
        summaries = []
        topic = self.last_by_kind.get("topic")
        for u in transcript:
            text = u["text"].strip()
            if len(text.split()) < 4:
                continue
            kind = next((k for rx, k in self.CUES if rx.search(text)), None)
            if kind is None:
                if topic is None:
                    kind = "topic"
                else:
                    continue
            label = self._label(text)
            nid = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
            parent = topic if kind != "topic" else None
            if kind in ("question", "risk") and self.last_by_kind.get("idea"):
                parent = self.last_by_kind["idea"]
            if kind == "decision" and self.last_by_kind.get("question"):
                parent = self.last_by_kind["question"]
            rel = {"decision": "answers", "risk": "contradicts", "question": "expands"}.get(kind, "expands")
            ops.append({"op": "add_node", "id": nid, "label": label, "kind": kind, "speaker": u.get("speaker"),
                        "parent": parent, "relation": rel, "detail": text})
            self.last_by_kind[kind] = nid
            if kind == "topic":
                topic = nid
            summaries.append(f"{u.get('speaker') or 'Someone'} raised {kind} '{label}'")
        notes = "\n".join(f"- {s}" for s in summaries)
        return AgentResult("; ".join(summaries)[:200], notes, ops)

    def _label(self, text: str) -> str:
        words = re.findall(r"[A-Za-z0-9'][A-Za-z0-9'\-]*", text)
        keep = [w for w in words if w.lower() not in self.STOP]
        label = " ".join((keep or words)[:5])
        return label[:1].upper() + label[1:]


def make_agent(name: str, command: str | None = None, model: str = "llama3.1", timeout: float = 180.0) -> Agent:
    if name == "heuristic":
        return HeuristicAgent()
    if command:
        return CommandAgent(command, stdin="{prompt}" not in command, model=model, timeout=timeout, name=name)
    if name in PRESETS:
        cmd, stdin = PRESETS[name]
        return CommandAgent(cmd, stdin=stdin, model=model, timeout=timeout, name=name)
    if name == "auto":
        for preset in ("claude", "codex", "gemini", "ollama"):
            a = make_agent(preset, model=model, timeout=timeout)
            if isinstance(a, CommandAgent) and a.available():
                return a
        return HeuristicAgent()
    raise ValueError(f"unknown agent '{name}' (use {', '.join([*PRESETS, 'auto', 'heuristic'])} or --agent-cmd)")
