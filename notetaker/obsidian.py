"""Obsidian note-taking sink.

Two modes:
  * `cli`   – drive the running Obsidian app through the `obsidian` command line
              (Obsidian 1.12+). Command templates are configurable because the
              CLI is young and its flags may change.
  * `files` – write Markdown straight into the vault folder. Obsidian picks the
              files up live, so this works even when the app or CLI is missing.
  * `auto`  – use the CLI when it is on PATH, falling back to files per call.

Layout inside the vault:
  <folder>/<session>/<session>.md      running meeting note (append-only)
  <folder>/<session>/ideas/<Idea>.md   one note per idea, wikilinked, so
                                       Obsidian's graph view mirrors the board
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

from .board import Board, Step

DEFAULT_TEMPLATES = {
    "create": ["obsidian", "create", "path={path}", "content={content}", "overwrite"],
    "append": ["obsidian", "append", "path={path}", "content={content}"],
}


def note_name(label: str) -> str:
    return re.sub(r'[\\/:*?"<>|#^\[\]]+', " ", label).strip()[:80] or "Untitled"


class ObsidianSink:
    def __init__(self, vault: Path | None, session: str, folder: str = "Whiteboard", mode: str = "auto",
                 vault_name: str | None = None, templates: dict | None = None):
        self.vault = Path(vault).expanduser() if vault else None
        self.session = session
        self.base = f"{folder}/{session}"
        self.vault_name = vault_name
        self.templates = templates or DEFAULT_TEMPLATES
        if mode == "auto":
            mode = "cli" if shutil.which("obsidian") else "files"
        if mode == "files" and not self.vault:
            raise ValueError("Obsidian 'files' mode needs --vault PATH (or install the obsidian CLI)")
        self.mode = mode
        self.errors: list[str] = []

    # ---------------------------------------------------------------- writes
    def _cli(self, kind: str, path: str, content: str) -> bool:
        argv = [a.format(path=path, content=content) for a in self.templates[kind]]
        if self.vault_name:
            argv.insert(1, f"vault={self.vault_name}")
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=20)
            if p.returncode == 0:
                return True
            self.errors.append(p.stderr.strip()[:300])
        except (OSError, subprocess.TimeoutExpired) as e:
            self.errors.append(str(e))
        return False

    def _file(self, path: str, content: str, append: bool) -> None:
        assert self.vault is not None
        f = self.vault / path
        f.parent.mkdir(parents=True, exist_ok=True)
        if append:
            with f.open("a", encoding="utf-8") as fh:
                fh.write(content)
        else:
            f.write_text(content, encoding="utf-8")

    def write(self, path: str, content: str, append: bool = False) -> None:
        if self.mode == "cli" and self._cli("append" if append else "create", path, content):
            return
        if self.vault:
            self._file(path, content, append)

    # ------------------------------------------------------------ high level
    @property
    def session_note(self) -> str:
        return f"{self.base}/{self.session}.md"

    def start(self, participants: list[str] | None = None) -> None:
        when = time.strftime("%Y-%m-%d %H:%M")
        people = ", ".join(participants or []) or "—"
        self.write(self.session_note,
                   f"---\ntype: whiteboard-session\nstarted: {when}\nparticipants: [{people}]\n---\n"
                   f"# {self.session}\n\nLive whiteboard session started {when}.\n", append=False)

    def record_step(self, board: Board, step: Step, notes: str) -> None:
        if not step.ops and not notes:
            return
        added = [o for o in step.ops if o["op"] == "add_node"]
        links = ", ".join(f"[[{note_name(o['label'])}]]" for o in added)
        clock = time.strftime("%H:%M:%S", time.localtime(step.ts))
        parts = [f"\n## Step {step.index} · {clock}\n"]
        if step.summary:
            parts.append(f"{step.summary}\n")
        if links:
            parts.append(f"\nNew on the board: {links}\n")
        if notes.strip():
            parts.append(f"\n{notes.strip()}\n")
        if step.transcript:
            quote = "\n".join(f"> **{u.get('speaker') or '?'}:** {u['text']}" for u in step.transcript)
            parts.append(f"\n> [!quote]- Transcript\n{quote}\n")
        self.write(self.session_note, "".join(parts), append=True)

        touched = {o.get("id") for o in step.ops} | {o.get("src") for o in step.ops} | {o.get("dst") for o in step.ops}
        for nid in touched:
            if nid and nid in board.nodes:
                self._write_idea(board, nid)

    def _write_idea(self, board: Board, nid: str) -> None:
        n = board.nodes[nid]
        out_edges = [e for e in board.edges if e.src == nid]
        in_edges = [e for e in board.edges if e.dst == nid]
        lines = [
            "---",
            f"kind: {n.kind}",
            f"speaker: {n.speaker or ''}",
            f"session: \"[[{self.session}]]\"",
            f"step: {n.born}",
            f"tags: [whiteboard, {n.kind}]",
            "---",
            f"# {n.label}",
            "",
        ]
        if n.detail:
            lines += [n.detail, ""]
        if in_edges:
            lines.append("## From")
            lines += [f"- {e.relation.replace('_', ' ')} ← [[{note_name(board.nodes[e.src].label)}]]"
                      for e in in_edges if e.src in board.nodes]
            lines.append("")
        if out_edges:
            lines.append("## Leads to")
            lines += [f"- {e.relation.replace('_', ' ')} → [[{note_name(board.nodes[e.dst].label)}]]"
                      for e in out_edges if e.dst in board.nodes]
            lines.append("")
        lines.append(f"Raised in [[{self.session}]] at step {n.born}.")
        self.write(f"{self.base}/ideas/{note_name(n.label)}.md", "\n".join(lines) + "\n", append=False)
