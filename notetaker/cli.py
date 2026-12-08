"""notetaker command line.

  notetaker run    – start a live whiteboard session
  notetaker view   – browse a finished session's history
  notetaker render – (re)render Manim clips for a session
  notetaker agents – show which local agent CLIs were found
  notetaker mics   – list microphones
  notetaker remote – phone remote: hub, network setup, device pairing
  notetaker mcp    – MCP server for your agent (sessions, pre-reads, boards)
  notetaker service / storage – keep the hub running; durable storage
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

from .agents import CommandAgent, HeuristicAgent, available_harnesses, make_agent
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


def cmd_mics(args) -> int:
    try:
        devices = sources.input_devices()
    except ImportError:
        raise SystemExit("needs the audio extra: pip install 'notetaker[audio]'")
    if args.json:
        import json
        print(json.dumps(devices))
        return 0
    if not devices:
        print("  no microphone found (connect one, or use `notetaker run browser` and type)")
    for d in devices:
        print(f"  {d['index']:3}  {d['name']}{'   (default)' if d['default'] else ''}")
    print("  use as --mic NAME=NUMBER, or in config.json: \"mics\": [\"Ana=NUMBER\", \"Ben=NUMBER\"]")
    return 0


def _tailscale() -> str | None:
    for c in (shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if c and Path(c).exists():
            return c
    return None


def cmd_remote(args) -> int:
    import json
    import subprocess
    from . import remote

    cfg = user_config.load()
    r = cfg["remote"]
    reg = remote.Registry()
    action = args.action
    if action == "serve":
        if args.port:
            r["port"] = args.port
        httpd = remote.serve(remote.Hub(cfg), r)
        scheme = "https" if r.get("tls_cert") else "http"
        print(f"[remote] hub on {scheme}://{r['bind']}:{r['port']} · devices reach it at {r.get('url') or '(run `notetaker remote setup`)'}"
              f" · network: {r.get('network') or 'this Mac only'} · {len(reg.devices())} registered device(s)",
              file=sys.stderr)

        def bye(*_a):
            print("[remote] stopping: finishing live sessions…", file=sys.stderr)
            threading.Thread(target=httpd.shutdown, daemon=True).start()

        signal.signal(signal.SIGINT, bye)
        signal.signal(signal.SIGTERM, bye)
        httpd.serve_forever()
        httpd.hub.stop_all()
        return 0
    if action == "setup":
        if args.network == "tailscale":
            ts = _tailscale()
            if not ts:
                raise SystemExit("Tailscale is not installed: https://tailscale.com/download")
            st = subprocess.run([ts, "status", "--json"], capture_output=True, text=True)
            try:
                info = json.loads(st.stdout)
            except ValueError:
                info = {}
            if info.get("BackendState") != "Running":
                raise SystemExit("Tailscale is not connected: open Tailscale and log in, then run this again.")
            dns = (info.get("Self") or {}).get("DNSName", "").rstrip(".")
            if not dns:
                raise SystemExit("could not read this Mac's tailnet name from `tailscale status`")
            p = subprocess.run([ts, "serve", "--bg", "--https=443", f"http://127.0.0.1:{r['port']}"],
                               capture_output=True, text=True)
            if p.returncode != 0:
                raise SystemExit(f"`tailscale serve` failed (HTTPS certificates must be enabled for your tailnet "
                                 f"in the admin console → DNS):\n{p.stderr.strip() or p.stdout.strip()}")
            r.update(network="tailscale", bind="127.0.0.1", url=f"https://{dns}", identity_header=None)
            if args.only_me:
                uid = str((info.get("Self") or {}).get("UserID", ""))
                me = ((info.get("User") or {}).get(uid) or {}).get("LoginName")
                if not me:
                    raise SystemExit("could not read your Tailscale login to restrict access; use --allow-identity")
                r["allowed_identities"] = [me]
        else:
            if not args.url:
                raise SystemExit("custom networks need --url: the HTTPS address devices will use, e.g. https://notes.lan:8770")
            if not args.url.startswith("https://"):
                print("[remote] warning: phones only allow the microphone on https:// pages; put a TLS proxy in "
                      "front or pass --tls-cert/--tls-key", file=sys.stderr)
            r.update(network="custom", url=args.url.rstrip("/"))
            if args.bind:
                r["bind"] = args.bind
            if args.allow:
                r["allowed_ips"] = args.allow
            if args.identity_header:
                r["identity_header"] = args.identity_header
            if args.tls_cert:
                r["tls_cert"], r["tls_key"] = args.tls_cert, args.tls_key
            if r["bind"] not in ("127.0.0.1", "::1") and not r.get("allowed_ips"):
                raise SystemExit("listening beyond this Mac needs --allow CIDR (e.g. --allow 192.168.1.0/24) so only "
                                 "your network can connect")
        if args.allow_identity:
            r["allowed_identities"] = args.allow_identity
        cfg["remote"] = r
        user_config.save(cfg)
        from .service import restart_if_installed
        if restart_if_installed():
            print("[remote] restarted the hub service with the new settings")
        print(f"[remote] devices will reach the hub at {r['url']} ({r['network']}). "
              f"Next: `notetaker remote` (or the menu bar), then `notetaker remote pair`.")
        return 0
    if action == "pair":
        code = reg.new_pairing(args.name)
        link = remote.pairing_link(cfg, code)
        print(f"Open this on the device within 10 minutes (single use):\n\n  {link}\n")
        try:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(link)
            qr.print_ascii(invert=True)
            if args.png:
                qrcode.make(link).save(args.png)
        except ImportError:
            print("(pip install qrcode to get a QR code here)")
        if not r.get("url"):
            print("note: no network set up yet, so only this Mac can open the link: run `notetaker remote setup ...`")
        return 0
    if action == "devices":
        devs = reg.devices()
        if not devs:
            print("  no registered devices (run `notetaker remote pair`)")
        for k, d in devs.items():
            print(f"  {k}  {d['name']:20} {d.get('identity') or '':24} last seen {time.ctime(d.get('last_seen', 0))}")
        return 0
    if action == "revoke":
        gone = reg.revoke(args.device)
        print(f"  revoked {', '.join(gone)}" if gone else f"  no device {args.device!r}")
        return 0 if gone else 1
    if action == "status":
        print(json.dumps({**r, "devices": len(reg.devices())}, indent=2))
        return 0
    return 1


def cmd_storage(args) -> int:
    from .storage import from_config
    cfg = user_config.load()
    mirror = from_config(cfg)
    root = Path(cfg["sessions"]).expanduser()
    print(f"  sessions folder: {root}")
    if not mirror:
        print('  bucket: none (set "storage": {"s3": {"bucket": ...}} in config.json to mirror sessions)')
        return 0 if args.action == "status" else 1
    print(f"  bucket: s3://{mirror.bucket}/{mirror.prefix}")
    if args.action == "push":
        n = sum(mirror.push(d.name) for d in sorted(root.iterdir()) if (d / "board.json").exists())
        print(f"  uploaded {n} changed file(s)")
    elif args.action == "restore":
        got = mirror.restore()
        print(f"  restored: {', '.join(got) or 'nothing missing'}")
    return 0


def cmd_service(args) -> int:
    from . import service
    return service.main(args)


def cmd_agents(_args) -> int:
    for h in available_harnesses(user_config.load().get("agents")):
        exe = h["command"].split()[0]
        where = shutil.which(exe) if h["name"] != "heuristic" else "built in"
        print(f"  {h['name']:8} {'✓ ' + where if h['available'] else '✗ not found'}")
    print(f"  {'obsidian':8} {'✓ ' + shutil.which('obsidian') if shutil.which('obsidian') else '✗ not found (notes are written to the vault folder directly)'}")
    print(f"  {'manim':8} {'✓' if _manim_available() else '✗ pip install manim (viewer falls back to its live sketch)'}")
    print(f"  {'ffmpeg':8} {'✓' if shutil.which('ffmpeg') else '✗ needed by manim'}")
    print(f"  config   {user_config.config_path()}")
    return 0


def _source(args, session: Session | None = None):
    s = args.source
    if s == "stdin":
        return sources.stdin_source()
    if s == "mic":
        on_status = (lambda text: session.set_source_status("mic · " + text)) if session else None
        return sources.mic_source(args.mic or args.default_mics, model=args.whisper_model,
                                  chunk_seconds=args.chunk_seconds, on_status=on_status)
    if s == "browser":  # only the viewer's text box / POST /api/utterance
        if session:
            session.set_source_status("type into the box on the right")
        return iter(threading.Event().wait, True)
    if s.startswith("file:"):
        return sources.file_source(Path(s[5:]), pace=args.pace)
    p = Path(s)
    if p.exists():
        return sources.file_source(p, pace=args.pace)
    raise SystemExit(f"unknown source {s!r}: use stdin, mic, browser or a transcript file path")


def cmd_run(args) -> int:
    name = args.name or time.strftime("session-%Y%m%d-%H%M")
    agent = make_agent(args.agent, command=args.agent_cmd, model=args.model, timeout=args.agent_timeout,
                       custom=user_config.load().get("agents"))
    if isinstance(agent, CommandAgent) and not agent.available():
        raise SystemExit(f"agent '{agent.name}' not found on PATH ({agent.command}). Try `notetaker agents`.")
    render = args.render and _manim_available()
    if args.render and not render:
        print("[notetaker] manim not installed: skipping Manim clips, the viewer will use its live sketch.", file=sys.stderr)
    obsidian = None
    if args.vault or args.obsidian == "cli":
        obsidian = ObsidianSink(args.vault, name, folder=args.folder, mode=args.obsidian, vault_name=args.vault_name)
    cfg = SessionConfig(name=name, root=Path(args.sessions), batch_utterances=args.batch, batch_seconds=args.batch_seconds,
                        render=render, render_quality=args.quality, keep_on_source_error=not args.no_server)
    session = Session(cfg, agent, obsidian)
    from .storage import from_config
    mirror = from_config(user_config.load())
    if mirror:
        session.listeners.append(mirror.listener(name))
    try:
        source = _source(args, session)  # validates microphones before anything else starts
    except SystemExit:
        if not any(cfg.dir.iterdir()):
            cfg.dir.rmdir()
        raise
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
    session.run(source)
    if mirror:
        mirror.push(name)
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

    mc = sub.add_parser("mics", help="list microphones (input devices)")
    mc.add_argument("--json", action="store_true")
    mc.set_defaults(fn=cmd_mics)

    rm = sub.add_parser("remote", help="phone remote: hub, network setup, device pairing")
    rsub = rm.add_subparsers(dest="action")
    rm.set_defaults(fn=cmd_remote, action="serve", port=None)
    rs = rsub.add_parser("serve", help="run the hub (default)")
    rs.add_argument("--port", type=int)
    st = rsub.add_parser("setup", help="choose how devices reach the hub")
    st.add_argument("network", choices=["tailscale", "custom"])
    st.add_argument("--url", help="custom: HTTPS address devices use")
    st.add_argument("--bind", help="custom: address to listen on (default 127.0.0.1, behind your proxy)")
    st.add_argument("--allow", action="append", help="custom: CIDR allowed to connect directly (repeatable)")
    st.add_argument("--identity-header", help="custom: header your proxy sets with the user identity")
    st.add_argument("--allow-identity", action="append", help="only these identities may use the hub (repeatable)")
    st.add_argument("--only-me", action="store_true", help="tailscale: only your own tailnet login may use it")
    st.add_argument("--tls-cert")
    st.add_argument("--tls-key")
    pr = rsub.add_parser("pair", help="one-time link + QR to register a device")
    pr.add_argument("--name", help="device name (otherwise the device names itself)")
    pr.add_argument("--png", help="also save the QR code as a PNG here")
    rsub.add_parser("devices", help="list registered devices")
    rv = rsub.add_parser("revoke", help="remove a registered device")
    rv.add_argument("device", help="device id or name")
    rsub.add_parser("status", help="show the remote settings")

    mp = sub.add_parser("mcp", help="MCP server so your agent can run sessions, seed pre-reads and read boards")
    mp.set_defaults(fn=lambda a: __import__("notetaker.mcp_server", fromlist=["main"]).main(a), action="serve")
    msub = mp.add_subparsers(dest="action")
    msub.add_parser("serve", help="run the stdio MCP server (what your agent launches)")
    ml = msub.add_parser("link", help="register this agent as a device of the hub")
    ml.add_argument("--pairing-link", help="a pairing link from `notetaker remote pair` on another machine")
    ml.add_argument("--name", help="device name shown on the hub")
    msub.add_parser("install", help="link and add the server to Claude Code (or print the config)")

    so = sub.add_parser("storage", help="durable storage: status, push sessions to the bucket, restore")
    so.add_argument("action", nargs="?", default="status", choices=["status", "push", "restore"])
    so.set_defaults(fn=cmd_storage)

    sv = sub.add_parser("service", help="run the phone hub as a background service (launchd / systemd)")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.set_defaults(fn=cmd_service)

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
