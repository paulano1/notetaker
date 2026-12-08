"""notetaker command line.

  notetaker run    – start a live whiteboard session
  notetaker view   – browse a finished session's history
  notetaker render – (re)render Manim clips for a session
  notetaker agents – show which local agent CLIs were found
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path

from .agents import PRESETS, CommandAgent, HeuristicAgent, make_agent
from .obsidian import ObsidianSink
from .session import Session, SessionConfig
from . import config as user_config
from . import sources


def _manim_available() -> bool:
    try:
        import manim  # noqa: F401
        return True
    except ImportError:
        return False


def cmd_agents(_args) -> int:
    for name, (cmd, _) in PRESETS.items():
        exe = cmd.split()[0]
        where = shutil.which(exe)
        print(f"  {name:8} {'✓ ' + where if where else '✗ not found'}")
    print(f"  {'obsidian':8} {'✓ ' + shutil.which('obsidian') if shutil.which('obsidian') else '✗ not found (notes are written to the vault folder directly)'}")
    print(f"  {'manim':8} {'✓' if _manim_available() else '✗ pip install manim (viewer falls back to its live sketch)'}")
    print(f"  {'ffmpeg':8} {'✓' if shutil.which('ffmpeg') else '✗ needed by manim'}")
    print(f"  config   {user_config.config_path()}")
    return 0


def _source(args):
    s = args.source
    if s == "stdin":
        return sources.stdin_source()
    if s == "mic":
        return sources.mic_source(args.mic or args.default_mics, model=args.whisper_model,
                                  chunk_seconds=args.chunk_seconds)
    if s == "browser":  # only the viewer's text box / POST /api/utterance
        return iter(threading.Event().wait, True)
    if s.startswith("file:"):
        return sources.file_source(Path(s[5:]), pace=args.pace)
    p = Path(s)
    if p.exists():
        return sources.file_source(p, pace=args.pace)
    raise SystemExit(f"unknown source {s!r}: use stdin, mic, browser or a transcript file path")


def cmd_run(args) -> int:
    name = args.name or time.strftime("session-%Y%m%d-%H%M")
    agent = make_agent(args.agent, command=args.agent_cmd, model=args.model, timeout=args.agent_timeout)
    if isinstance(agent, CommandAgent) and not agent.available():
        raise SystemExit(f"agent '{agent.name}' not found on PATH ({agent.command}). Try `notetaker agents`.")
    render = args.render and _manim_available()
    if args.render and not render:
        print("[notetaker] manim not installed: skipping Manim clips, the viewer will use its live sketch.", file=sys.stderr)
    obsidian = None
    if args.vault or args.obsidian == "cli":
        obsidian = ObsidianSink(args.vault, name, folder=args.folder, mode=args.obsidian, vault_name=args.vault_name)
    cfg = SessionConfig(name=name, root=Path(args.sessions), batch_utterances=args.batch, batch_seconds=args.batch_seconds,
                        render=render, render_quality=args.quality)
    session = Session(cfg, agent, obsidian)
    print(f"[notetaker] session '{name}' · agent: {getattr(agent, 'name', agent)} · "
          f"notes: {obsidian.mode + ' → ' + (str(args.vault) if args.vault else args.vault_name or 'active vault') if obsidian else 'off'} · "
          f"manim: {'on' if render else 'off'}", file=sys.stderr)
    if not args.no_server:
        serve_and_open(session, args)

    stops = []

    def on_signal(signum, frame):  # first Ctrl-C / SIGTERM: wrap up; second: quit now
        if stops:
            os._exit(130)
        stops.append(signum)
        print("[notetaker] stopping: processing what was said so far…", file=sys.stderr)
        session.stop()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    session.run(_source(args))
    print(f"[notetaker] done: {cfg.dir}", file=sys.stderr)
    if not args.no_server and args.stay:
        print("[notetaker] viewer still running; Ctrl-C to quit", file=sys.stderr)
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
    return 0


def serve_and_open(session: Session, args) -> None:
    from .server import serve
    serve(session, port=args.port)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"[notetaker] viewer: {url}", file=sys.stderr)
    if args.open:
        webbrowser.open(url)


def _load_session(args) -> Session:
    d = Path(args.sessions) / args.name
    if not (d / "board.json").exists():
        raise SystemExit(f"no session at {d}")
    return Session(SessionConfig(name=args.name, root=Path(args.sessions), render_quality=getattr(args, "quality", "low_quality")),
                   HeuristicAgent())


def cmd_view(args) -> int:
    session = _load_session(args)
    session.status.update(agent="history", state="replay")
    serve_and_open(session, args)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_render(args) -> int:
    if not _manim_available():
        raise SystemExit("pip install manim")
    session = _load_session(args)
    if args.force:
        session.renders.clear()
    session.render_all()
    print(f"[notetaker] rendered {len(session.renders)} steps into {session.cfg.dir}", file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="notetaker", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sessions", help="where session folders live (default ~/.notetaker/sessions)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="start a live session")
    r.add_argument("source", nargs="?", default="stdin", help="stdin | mic | browser | <transcript file>")
    r.add_argument("--name", help="session name (default session-YYYYmmdd-HHMM)")
    r.add_argument("--agent", default="auto", help="claude | codex | gemini | ollama | heuristic | auto (default)")
    r.add_argument("--agent-cmd", help="custom agent command; prompt goes to stdin, or use {prompt} as an argument")
    r.add_argument("--model", default="llama3.1", help="model for the ollama preset")
    r.add_argument("--agent-timeout", type=float, default=180)
    r.add_argument("--vault", type=Path, help="Obsidian vault folder (enables notes)")
    r.add_argument("--vault-name", help="vault name for the obsidian CLI (default: active vault)")
    r.add_argument("--obsidian", default="auto", choices=["auto", "cli", "files"], help="how to write notes")
    r.add_argument("--folder", default="Whiteboard", help="folder inside the vault")
    r.add_argument("--batch", type=int, default=4, help="utterances per agent call")
    r.add_argument("--batch-seconds", type=float, default=20, help="max seconds before a partial batch is sent")
    r.add_argument("--no-render", dest="render", action="store_false", help="skip Manim clips")
    r.add_argument("--quality", default="low_quality", help="manim quality: low_quality | medium_quality | high_quality")
    r.add_argument("--mic", action="append", default=[], help="NAME=DEVICE, once per speaker (mic source; default from config)")
    r.add_argument("--whisper-model", default="base.en")
    r.add_argument("--chunk-seconds", type=float, default=6.0)
    r.add_argument("--pace", type=float, default=0.0, help="seconds between lines when replaying a file")
    r.add_argument("--port", type=int, default=8765)
    r.add_argument("--no-server", action="store_true")
    r.add_argument("--open", action="store_true", help="open the viewer in a browser")
    r.add_argument("--stay", action="store_true", help="keep the viewer up after the source ends")
    r.set_defaults(fn=cmd_run)

    v = sub.add_parser("view", help="browse a session's history")
    v.add_argument("name")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--open", action="store_true")
    v.set_defaults(fn=cmd_view)

    rr = sub.add_parser("render", help="render Manim clips for a session")
    rr.add_argument("name")
    rr.add_argument("--quality", default="low_quality")
    rr.add_argument("--force", action="store_true", help="re-render steps that already have clips")
    rr.set_defaults(fn=cmd_render)

    a = sub.add_parser("agents", help="list local agent CLIs found on PATH")
    a.set_defaults(fn=cmd_agents)

    m = sub.add_parser("menubar", help="macOS menu-bar app")
    m.set_defaults(fn=lambda _a: __import__("notetaker.menubar", fromlist=["main"]).main())

    cfg = user_config.load()
    if cfg.get("path"):
        os.environ["PATH"] = cfg["path"]
    ap.set_defaults(sessions=cfg["sessions"])
    r.set_defaults(agent=cfg["agent"], agent_cmd=cfg["agent_cmd"], model=cfg["model"],
                   vault=Path(cfg["vault"]).expanduser() if cfg["vault"] else None, vault_name=cfg["vault_name"],
                   obsidian=cfg["obsidian"], folder=cfg["folder"], default_mics=cfg["mics"],
                   whisper_model=cfg["whisper_model"], port=cfg["port"], quality=cfg["quality"],
                   batch=cfg["batch"], batch_seconds=cfg["batch_seconds"])
    v.set_defaults(port=cfg["port"] + 1)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
