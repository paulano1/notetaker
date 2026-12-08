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
  <folder>/<session>/<session> – board.md
                                       the current board (rewritten each step):
                                       tasks, tables and Mermaid flowcharts
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from .board import Board, Step

DEFAULT_TEMPLATES = {
    "create": ["obsidian", "create", "path={path}", "content={content}", "overwrite"],
    "append": ["obsidian", "append", "path={path}", "content={content}"],
}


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

    @property
    def board_note(self) -> str:
        return f"{self.base}/{self.session} – board.md"

    def record_step(self, board: Board, step: Step, notes: str) -> None:
        if not any(step.diff.values()) and not notes.strip():
            return
        clock = time.strftime("%H:%M:%S", time.localtime(step.ts))
        parts = [f"\n## {clock} · step {step.index}\n"]
        if step.summary:
            parts.append(f"{step.summary}\n")
        if step.changes:
            parts.append("\n" + "\n".join(f"- {c}" for c in step.changes) + "\n")
        if notes.strip():
            parts.append(f"\n{notes.strip()}\n")
        if step.transcript:
            quote = "\n".join(f"> **{u.get('speaker') or '?'}:** {u['text']}" for u in step.transcript)
            parts.append(f"\n> [!quote]- Transcript\n{quote}\n")
        self.write(self.session_note, "".join(parts), append=True)
        self.write(self.board_note, board_markdown(step.board, self.session, step.index), append=False)


def _status_md(it: dict) -> str:
    text = it["text"] + (f" — {it['owner']}" if it.get("owner") else "")
    st = it.get("status")
    if st == "rejected":
        text = f"~~{text}~~"
    elif st == "decided":
        text = f"**{text}** ✓"
    if it.get("note"):
        text += f" → *{it['note']}*"
    return text


def board_markdown(b: dict, session: str, step: int) -> str:
    """The board as an Obsidian note: tasks, tables and Mermaid flowcharts."""
    out = ["---", "type: whiteboard", f"session: \"[[{session}]]\"", f"step: {step}", "---",
           f"# {b.get('title', '')}", ""]
    if b.get("subtitle"):
        out += [f"*{b['subtitle']}*", ""]
    for sec in b.get("sections", []):
        out += [f"## {sec['title']}", ""]
        k = sec["kind"]
        if k == "text":
            out += [it["text"] for it in sec["items"]] + [""]
        elif k in ("list", "checklist"):
            for it in sec["items"]:
                box = ("- [x] " if it.get("status") == "done" else "- [ ] ") if k == "checklist" or it.get("type") == "action" else "- "
                q = "❓ " if it.get("type") == "question" and it.get("status") != "answered" else ""
                out.append(box + q + _status_md(it))
                out += [f"    - {_status_md(c)}" for c in it.get("children", [])]
            out.append("")
        elif k == "flow":
            out += ["```mermaid", "flowchart LR"]
            for it in sec["items"]:
                label = it["text"].replace('"', "'")
                out.append(f'    {it["id"].replace("-", "_")}["{label}"]')
            for a, bb, lab in sec.get("links", []):
                arrow = f'-->|"{lab}"|' if lab else "-->"
                out.append(f'    {a.replace("-", "_")} {arrow} {bb.replace("-", "_")}')
            out += ["```", ""]
        elif k == "table":
            out.append("| " + " | ".join(sec["columns"]) + " |")
            out.append("|" + " --- |" * len(sec["columns"]))
            for r in sec["rows"]:
                cells = [c.replace("|", "/") for c in r["cells"]]
                if r.get("status") == "rejected":
                    cells = [f"~~{c}~~" if c else c for c in cells]
                elif r.get("status") == "decided":
                    cells[0] = f"**{cells[0]}** ✓"
                out.append("| " + " | ".join(cells) + " |")
            out.append("")
    return "\n".join(out) + "\n"
