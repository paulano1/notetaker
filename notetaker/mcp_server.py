"""MCP server: let your coding agent run the whiteboard.

    notetaker mcp link                 register this agent as a device of the hub on this machine
    notetaker mcp link --pairing-link "https://…/#hub=…&code=…"     (an agent on another machine)
    notetaker mcp install              add it to Claude Code (`claude mcp add`), or print the config for others
    notetaker mcp                      the stdio server your agent launches

The server is a client of the hub. It holds its own device token (in ~/.notetaker/mcp.json, owner-only)
and goes through the same network, identity and device checks as a phone, so it can be revoked like one.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import config as user_config

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".rst", ".csv", ".tsv", ".json", ".yaml", ".yml", ".html", ".htm",
                 ".xml", ".org", ".tex"}
MAX_FILE = 1024 * 1024


def _creds_path() -> Path:
    return user_config.HOME / "mcp.json"


def _hub_url(cfg: dict) -> str:
    r = cfg["remote"]
    return (os.environ.get("NOTETAKER_HUB_URL") or r.get("url") or f"http://127.0.0.1:{r['port']}").rstrip("/")


class Hub:
    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url.rstrip("/"), token

    @classmethod
    def from_env(cls) -> "Hub":
        if os.environ.get("NOTETAKER_TOKEN"):
            return cls(_hub_url(user_config.load()), os.environ["NOTETAKER_TOKEN"])
        p = _creds_path()
        if not p.exists():
            raise RuntimeError("notetaker MCP is not linked to a hub yet: run `notetaker mcp link`")
        c = json.loads(p.read_text())
        return cls(c["hub"], c["token"])

    def call(self, path: str, body=None, method: str | None = None, raw: bool = False):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method or ("POST" if data else "GET"),
                                     headers={"Authorization": "Bearer " + self.token,
                                              **({"Content-Type": "application/json"} if data else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                payload = r.read()
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error", e.reason)
            except ValueError:
                msg = e.reason
            raise RuntimeError(f"hub refused ({e.code}): {msg}") from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"cannot reach the hub at {self.url} ({e.reason}). Is `notetaker remote` running?") from None
        return payload.decode() if raw else json.loads(payload or b"null")


def _read_doc(path: str) -> tuple[str, str]:
    p = Path(path).expanduser()
    if not p.is_file():
        raise RuntimeError(f"no such file: {p}")
    if p.stat().st_size > MAX_FILE * 4:
        raise RuntimeError(f"{p.name} is larger than 4 MB; pass the relevant part as text instead")
    if p.suffix.lower() == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise RuntimeError("reading PDFs needs pypdf (pip install pypdf); or extract the text and pass it as text")
        text = "\n".join(page.extract_text() or "" for page in PdfReader(str(p)).pages)
    elif p.suffix.lower() in TEXT_SUFFIXES or not p.suffix:
        text = p.read_text(encoding="utf-8", errors="replace")
    else:
        raise RuntimeError(f"unsupported file type {p.suffix}: use text, Markdown or PDF, or pass the text directly")
    return p.stem, text[:MAX_FILE]


def build_server():
    import functools

    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer(
        name="notetaker",
        title="Notetaker whiteboard",
        log_level="WARNING",
        instructions=(
            "Notetaker keeps a live whiteboard of a conversation on the user's own hub. Start a session, seed it with "
            "pre-read documents (agenda, brief, spec) so the facilitator knows the context, feed it lines of "
            "conversation if you have them, and read the board back as Markdown or JSON. Sessions keep running until "
            "stopped; boards are kept with their full history."),
    )

    def hub() -> Hub:
        return Hub.from_env()

    def tool(description: str):  # noqa: F811
        """Register a tool whose anticipated failures (hub refused, file missing…) reach the agent as readable errors."""
        def deco(fn):
            @functools.wraps(fn)
            def wrapped(*a, **kw):
                try:
                    return fn(*a, **kw)
                except RuntimeError as e:
                    raise ToolError(str(e)) from None
            return server.tool(description=description)(wrapped)
        return deco

    def sess(name: str) -> str:
        return "/api/sessions/" + quote(name, safe="")

    @tool("Check the connection to the hub: which device this agent is, the facilitator harnesses "
                             "available, and the sessions (live first).")
    def status() -> dict:
        h = hub()
        return {"hub": h.url, "me": h.call("/api/me"), "harnesses": h.call("/api/harnesses"),
                "sessions": h.call("/api/sessions")[:20]}

    @tool("List whiteboard sessions (live first) with title, number of steps and last update.")
    def list_sessions() -> list:
        return hub().call("/api/sessions")

    @tool("Start a live whiteboard session (or reattach to a running one with the same name). "
                             "Optionally seed pre-read documents: local file paths (text, Markdown, PDF) and/or text. "
                             "harness picks the facilitator (e.g. 'claude', 'codex'); omit it for the hub's default.")
    def start_session(name: str, harness: str | None = None, preread_files: list[str] | None = None,
                      preread_text: str | None = None, preread_title: str | None = None) -> dict:
        docs = [dict(zip(("title", "text"), _read_doc(f))) for f in (preread_files or [])]
        if preread_text:
            docs.append({"title": preread_title or "Pre-read", "text": preread_text})
        return hub().call("/api/sessions", {"name": name, "harness": harness, "preread": docs})

    @tool("Add a pre-read document to a live session, from a local file path (text, Markdown, PDF) "
                             "or from text. The facilitator uses it as background (names, agenda items); only what "
                             "is discussed goes on the board.")
    def add_preread(session: str, file_path: str | None = None, text: str | None = None,
                    title: str | None = None) -> dict:
        if file_path:
            t, body = _read_doc(file_path)
            title, text = title or t, body
        if not text:
            raise RuntimeError("give file_path or text")
        return hub().call(sess(session) + "/preread", {"title": title or "Pre-read", "text": text})

    @tool("Add a line of conversation to a live session, as if it was said (e.g. from your own "
                             "transcript or notes). speaker labels who said it.")
    def say(session: str, text: str, speaker: str | None = None) -> dict:
        return hub().call(sess(session) + "/utterance", {"text": text, "speaker": speaker})

    @tool("Read the current board of a session. format: 'markdown' (default, best for reading) "
                             "or 'json' (structured zones and items, with status, owners and history size).")
    def get_board(session: str, format: str = "markdown") -> str | dict:
        h = hub()
        if format == "json":
            st = h.call(sess(session) + "/state")
            hist = st["history"]
            return {"session": session, "live": st["live"], "steps": len(hist), "preread": st.get("preread", []),
                    "board": hist[-1]["board"] if hist else None, "last_change": hist[-1]["summary"] if hist else None}
        return h.call(sess(session) + "/markdown", raw=True)

    @tool("Read what was said in a session (most recent lines last).")
    def get_transcript(session: str, last: int = 80) -> list:
        st = hub().call(sess(session) + "/state")
        lines = [u for s in st["history"] for u in s["transcript"]]
        return [{"speaker": u.get("speaker"), "text": u["text"]} for u in lines[-max(1, min(last, 2000)):]]

    @tool("End a live session. The hub finishes the last notes and keeps the board and history.")
    def stop_session(session: str) -> dict:
        return hub().call(sess(session) + "/stop", {})

    return server


# --------------------------------------------------------------------------- linking
def link(pairing_link: str | None = None, name: str | None = None) -> dict:
    """Register this agent as a hub device and store its token (owner-only file)."""
    cfg = user_config.load()
    if pairing_link:
        u = urlparse(pairing_link)
        frag = parse_qs(u.fragment)
        code = (frag.get("code") or [None])[0]
        hub_url = unquote((frag.get("hub") or [f"{u.scheme}://{u.netloc}"])[0])
        if not code:
            raise SystemExit("that is not a pairing link (it should contain #hub=…&code=…)")
    else:
        from .remote import Registry
        code, hub_url = Registry().new_pairing(), _hub_url(cfg)
    label = name or f"agent on {socket.gethostname().split('.')[0]}"
    req = urllib.request.Request(hub_url.rstrip("/") + "/api/pair", method="POST",
                                 data=json.dumps({"code": code, "device": label}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit(f"the hub refused pairing ({e.code}): {e.read().decode()[:300]}")
    except urllib.error.URLError as e:
        raise SystemExit(f"cannot reach the hub at {hub_url} ({e.reason}); start it with `notetaker remote`")
    p = _creds_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"hub": hub_url.rstrip("/"), "token": res["token"], "device": res["id"]}, fh)
    return {"hub": hub_url, "device": res["id"], "name": label}


def install() -> int:
    cmd = [sys.executable, "-m", "notetaker", "mcp"]
    env = {k: os.environ[k] for k in ("NOTETAKER_HOME", "NOTETAKER_CONFIG") if k in os.environ}
    if shutil.which("claude"):
        args = ["claude", "mcp", "add", "notetaker", "--scope", "user"]
        for k, v in env.items():
            args += ["-e", f"{k}={v}"]
        r = subprocess.run([*args, "--", *cmd], capture_output=True, text=True)
        print(r.stdout.strip() or r.stderr.strip())
        if r.returncode == 0:
            print("  added to Claude Code (user scope). Try: “start a notetaker session called Planning”.")
    print("\n  For other MCP clients, add this server:")
    print(json.dumps({"mcpServers": {"notetaker": {"command": cmd[0], "args": cmd[1:], **({"env": env} if env else {})}}},
                     indent=2))
    return 0


def main(args) -> int:
    action = getattr(args, "action", None) or "serve"
    if action == "link":
        info = link(args.pairing_link, args.name)
        print(f"  linked: this agent is device {info['device']} ({info['name']}) of {info['hub']}")
        print("  revoke it any time with `notetaker remote revoke " + info["device"] + "`")
        return 0
    if action == "install":
        if not _creds_path().exists() and not os.environ.get("NOTETAKER_TOKEN"):
            info = link(None, None)
            print(f"  linked as device {info['device']}")
        return install()
    build_server().run("stdio")
    return 0
