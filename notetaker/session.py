"""Live session: transcript -> agent -> board -> (Obsidian, Manim, viewer).

Three threads, connected by queues, so a slow agent or renderer never makes
the session drop speech:

  source  ──utterances──▶  scribe  ──steps──▶  renderer
                             │                    │
                             ├─▶ Obsidian notes   └─▶ viewer (SSE)
                             └─▶ board.json

The scribe batches utterances (by count or age) while the agent is busy, so
when the conversation speeds up, batches simply get bigger.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .agents import Agent, HeuristicAgent
from .board import Board
from .obsidian import ObsidianSink

_END = object()


@dataclass
class SessionConfig:
    name: str
    root: Path = Path("sessions")
    batch_utterances: int = 4
    batch_seconds: float = 20.0
    render: bool = True
    render_quality: str = "low_quality"
    fallback_to_heuristic: bool = True
    wrapup: bool = True  # at the end, one pass over the whole transcript to make sure nothing was missed
    keep_on_source_error: bool = False  # e.g. mic unplugged: keep the session so people can type into the viewer

    @property
    def dir(self) -> Path:
        return self.root / self.name


@dataclass
class Session:
    cfg: SessionConfig
    agent: Agent
    obsidian: ObsidianSink | None = None
    board: Board = field(default_factory=Board)
    listeners: list[Callable[[dict], None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.cfg.dir.mkdir(parents=True, exist_ok=True)
        bj = self.cfg.dir / "board.json"
        if bj.exists():  # resume
            self.board = Board.load(bj)
        self.renders = self._load_renders()
        self.transcript_path = self.cfg.dir / "transcript.jsonl"
        self._utts: queue.Queue = queue.Queue()
        self._renders_q: queue.Queue = queue.Queue()
        self._fallback = HeuristicAgent()
        self.status = {"agent": getattr(self.agent, "name", "agent"), "state": "idle", "error": None,
                       "source": None, "source_error": None}
        self._lock = threading.Lock()
        self._context: list[dict] = [u for st in self.board.history for u in st.transcript]
        self.preread: list[dict] = self._load_preread()

    # -------------------------------------------------------------- plumbing
    def emit(self, event: dict) -> None:
        for fn in list(self.listeners):
            try:
                fn(event)
            except Exception:  # a dead browser tab must not kill the session
                pass

    def _load_preread(self) -> list[dict]:
        p = self.cfg.dir / "preread.json"
        return json.loads(p.read_text()) if p.exists() else []

    def add_preread(self, title: str, text: str) -> dict:
        """Seed a pre-read document (agenda, brief, spec…); the facilitator uses it as background."""
        doc = {"title": (title or "document").strip()[:120], "text": text.strip()[:200_000], "ts": time.time()}
        with self._lock:
            self.preread = [d for d in self.preread if d["title"] != doc["title"]] + [doc]
            (self.cfg.dir / "preread.json").write_text(json.dumps(self.preread, indent=1))
        self.emit({"type": "preread", "preread": [{"title": d["title"], "chars": len(d["text"])} for d in self.preread]})
        return doc

    def _load_renders(self) -> dict:
        p = self.cfg.dir / "renders.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def _save_renders(self) -> None:
        (self.cfg.dir / "renders.json").write_text(json.dumps(self.renders, indent=1))

    def state(self) -> dict:
        with self._lock:
            from dataclasses import asdict
            return {"session": self.cfg.name, "status": self.status, "renders": self.renders,
                    "preread": [{"title": d["title"], "chars": len(d["text"])} for d in self.preread],
                    "history": [asdict(s) for s in self.board.history]}

    def set_source_status(self, text: str | None, error: str | None = None) -> None:
        self._set_status(source=text, source_error=error)

    def _set_status(self, **kw) -> None:
        self.status.update(kw)
        self.emit({"type": "status", "status": self.status})

    # --------------------------------------------------------------- running
    def stop(self) -> None:
        """Finish gracefully: process what was heard so far, then end the session."""
        self._utts.put(_END)

    def feed(self, utterance: dict) -> None:
        self._utts.put(utterance)

    def run(self, source: Iterable[dict], *, block: bool = True) -> None:
        if self.obsidian and not self.board.history:
            self.obsidian.start()
        threads = [threading.Thread(target=self._scribe_loop, name="scribe", daemon=True)]
        if self.cfg.render:
            threads.append(threading.Thread(target=self._render_loop, name="render", daemon=True))
        for t in threads:
            t.start()

        def pump():
            try:
                for u in source:
                    self.feed(u)
            except BaseException as e:  # noqa: BLE001 - a broken mic must never vanish silently
                msg = str(e) if isinstance(e, SystemExit) else f"{type(e).__name__}: {e}"
                print(f"[notetaker] transcript source failed: {msg}", file=sys.stderr)
                self.set_source_status("stopped", error=msg)
                if self.cfg.keep_on_source_error:
                    return  # the viewer's text box still feeds the session; stop() ends it
            self._utts.put(_END)

        src = threading.Thread(target=pump, name="source", daemon=True)
        src.start()
        if block:
            threads[0].join()
            if self.cfg.render:
                self._renders_q.put(_END)
                threads[1].join()
            self._set_status(state="done")

    def _scribe_loop(self) -> None:
        buf: list[dict] = []
        first_at = None
        ended = False
        while not ended:
            timeout = None if not buf else max(0.1, self.cfg.batch_seconds - (time.time() - first_at))
            try:
                item = self._utts.get(timeout=timeout)
            except queue.Empty:
                item = None
            if item is _END:
                ended = True
            elif item is not None:
                if not buf:
                    first_at = time.time()
                buf.append(item)
                with self.transcript_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(item) + "\n")
                self.emit({"type": "utterance", "utterance": item})
                # drain anything else already waiting
                while True:
                    try:
                        nxt = self._utts.get_nowait()
                    except queue.Empty:
                        break
                    if nxt is _END:
                        ended = True
                        break
                    buf.append(nxt)
                    with self.transcript_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(nxt) + "\n")
                    self.emit({"type": "utterance", "utterance": nxt})
            n = self.cfg.batch_utterances
            while len(buf) >= n:  # full batches: one history step each
                self.process(buf[:n])
                buf = buf[n:]
                first_at = time.time()
            if buf and (ended or time.time() - first_at >= self.cfg.batch_seconds):
                self.process(buf)
                buf = []
        self.wrap_up()

    def wrap_up(self) -> None:
        """Final tidy-up: the facilitator re-reads the whole meeting so decisions and actions said in passing land
        on the board. Kept as its own history step; on failure the board simply stays as it was."""
        if not self.cfg.wrapup or not self._context or getattr(self.agent, "name", "") == "heuristic":
            return
        self._set_status(state="wrapping up", error=None)
        try:
            res = self.agent.run(self.board.current, self._context, None, preread=self.preread or None, final=True)
        except Exception as e:  # noqa: BLE001
            print(f"[notetaker] wrap-up failed: {type(e).__name__}: {e}", file=sys.stderr)
            self._set_status(state="ready")
            return
        with self._lock:
            step = self.board.commit(res.board, summary=res.summary or "Final tidy-up of the board", transcript=[])
            self.board.save(self.cfg.dir / "board.json")
        if self.obsidian:
            try:
                self.obsidian.record_step(self.board, step, res.notes)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        from dataclasses import asdict
        self.emit({"type": "step", "step": asdict(step)})
        self._set_status(state="ready")
        if self.cfg.render and any(step.diff.values()):
            self._renders_q.put(step.index)

    def process(self, batch: list[dict]) -> None:
        """Run the agent on one batch of utterances and commit the revised board."""
        self._set_status(state="thinking", error=None)
        context = self._context[-12:]
        try:
            res = self.agent.run(self.board.current, batch, context, preread=self.preread or None)
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
            print(f"[notetaker] agent failed: {err}", file=sys.stderr)
            if not self.cfg.fallback_to_heuristic:
                self._set_status(state="error", error=err)
                return
            res = self._fallback.run(self.board.current, batch, context, preread=self.preread or None)
            self.status["error"] = err
        self._context.extend(batch)
        with self._lock:
            step = self.board.commit(res.board, summary=res.summary, transcript=batch)
            self.board.save(self.cfg.dir / "board.json")
        if self.obsidian:
            try:
                self.obsidian.record_step(self.board, step, res.notes)
            except Exception:  # noqa: BLE001
                traceback.print_exc()
        from dataclasses import asdict
        self.emit({"type": "step", "step": asdict(step)})
        self._set_status(state="ready")
        if self.cfg.render and any(step.diff.values()):
            self._renders_q.put(step.index)

    def _render_loop(self) -> None:
        while True:
            idx = self._renders_q.get()
            if idx is _END:
                return
            try:
                p = subprocess.run([sys.executable, "-m", "notetaker.manim_board", str(self.cfg.dir), str(idx),
                                    self.cfg.render_quality], capture_output=True, text=True, timeout=600)
                if p.returncode != 0:
                    print(f"[notetaker] render {idx} failed:\n{p.stderr[-1500:]}", file=sys.stderr)
                    continue
                info = json.loads(p.stdout.strip().splitlines()[-1])
            except Exception as e:  # noqa: BLE001
                print(f"[notetaker] render {idx} failed: {e}", file=sys.stderr)
                continue
            with self._lock:
                self.renders[str(idx)] = info
                self._save_renders()
            self.emit({"type": "render", "render": info})

    def render_all(self) -> None:
        """Render every step that has no clip yet (e.g. after a session ran with --no-render)."""
        for s in self.board.history:
            if str(s.index) not in self.renders and any(s.diff.values()):
                self._renders_q.put(s.index)
        self._renders_q.put(_END)
        self._render_loop()
