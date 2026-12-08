"""Phone remote: a hub on the Mac that your registered devices drive over a private network.

    notetaker remote                     run the hub (the menu-bar app can run it for you)
    notetaker remote setup tailscale     publish it to your tailnet with `tailscale serve` (HTTPS)
    notetaker remote setup custom --url https://notes.lan:8770 [--bind 0.0.0.0 --allow 192.168.1.0/24 --tls-cert … --tls-key …]
    notetaker remote pair                one-time link + QR code to register a phone
    notetaker remote devices             list registered devices
    notetaker remote revoke <id|name>    remove a device

The hub serves the phone app itself, so the app, the audio and the board never leave
your network. The Mac still does all the work: speech-to-text (faster-whisper), the
facilitator harness (Claude Code on your subscription, Codex, or any command from
config.json → "agents"), Obsidian notes and Manim clips.

Every API request passes, in order:
  1. network     the client address is loopback (behind tailscale serve / your proxy) or in `allowed_ips`
  2. identity    if `identity_header` is set (Tailscale-User-Login on a tailnet), the proxy must have set it,
                 and it must be in `allowed_identities` when that list is non-empty
  3. origin      browsers may only call from the hub's own origin (or `origins`)
  4. device      `Authorization: Bearer <device-id>.<secret>` of a registered, unrevoked device
Repeated failures from one client are locked out for a while. Secrets are stored hashed.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import queue
import re
import secrets
import socket
import ssl
import sys
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import config as user_config
from .agents import available_harnesses, make_agent
from .board import Board
from .layout import layout_board
from .obsidian import ObsidianSink, board_markdown
from .session import Session, SessionConfig

APP_DIR = Path(__file__).parent / "remote_app"
PAIR_TTL = 10 * 60
MAX_JSON = 64 * 1024
MAX_AUDIO = 4 * 1024 * 1024          # ~2 minutes of 16 kHz int16 mono
MAX_DOC = 1024 * 1024                # one pre-read document (text)
LOCKOUT_FAILS, LOCKOUT_WINDOW, LOCKOUT_FOR = 8, 600, 900
NAME_RX = re.compile(r"^[\w][\w .-]{0,79}$")
TAILNET_IPS = ["100.64.0.0/10", "fd7a:115c:a1e0::/48"]
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data: blob:; connect-src 'self'; media-src 'self' blob:; "
                               "worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                               "form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Permissions-Policy": "microphone=(self), camera=(), geolocation=()",
    "Cache-Control": "no-store",
}


def _h(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


# --------------------------------------------------------------------------- device registry
class Registry:
    """Registered devices and pending pairing codes, in ~/.notetaker/remote/ (owner-only files)."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root or (user_config.HOME / "remote")
        self.lock = threading.Lock()

    def _path(self, name: str) -> Path:
        return self.root / name

    def _read(self, name: str) -> dict:
        try:
            return json.loads(self._path(name).read_text())
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        p = self._path(name)
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=1)
        tmp.replace(p)

    # pairing codes ------------------------------------------------------------
    def new_pairing(self, label: str | None = None) -> str:
        code = secrets.token_urlsafe(18)
        with self.lock:
            codes = {k: v for k, v in self._read("pairing.json").items() if v["expires"] > time.time()}
            codes[_h(code)] = {"expires": time.time() + PAIR_TTL, "label": label}
            self._write("pairing.json", codes)
        return code

    def redeem(self, code: str, device_name: str, identity: str | None) -> tuple[str, str]:
        with self.lock:
            codes = self._read("pairing.json")
            entry = codes.pop(_h(code), None)
            self._write("pairing.json", {k: v for k, v in codes.items() if v["expires"] > time.time()})
            if not entry or entry["expires"] < time.time():
                raise PermissionError("pairing code is invalid or expired: make a new one on the Mac")
            devices = self._read("devices.json")
            dev_id = secrets.token_hex(6)
            secret = secrets.token_urlsafe(32)
            devices[dev_id] = {"name": (entry.get("label") or device_name or "device")[:60], "hash": _h(secret),
                               "identity": identity, "created": time.time(), "last_seen": time.time()}
            self._write("devices.json", devices)
        return dev_id, f"{dev_id}.{secret}"

    # devices ------------------------------------------------------------------
    def check(self, token: str) -> tuple[str, dict] | None:
        dev_id, _, secret = (token or "").partition(".")
        if not dev_id or not secret:
            return None
        dev = self._read("devices.json").get(dev_id)
        if not dev or not hmac.compare_digest(dev["hash"], _h(secret)):
            return None
        if time.time() - dev.get("last_seen", 0) > 300:
            with self.lock:
                devices = self._read("devices.json")
                if dev_id in devices:
                    devices[dev_id]["last_seen"] = time.time()
                    self._write("devices.json", devices)
        return dev_id, dev

    def devices(self) -> dict:
        return self._read("devices.json")

    def revoke(self, key: str) -> list[str]:
        with self.lock:
            devices = self._read("devices.json")
            gone = [k for k, d in devices.items() if k == key or d["name"] == key]
            for k in gone:
                devices.pop(k)
            self._write("devices.json", devices)
        return gone


# --------------------------------------------------------------------------- access control
class Gate:
    def __init__(self, rcfg: dict) -> None:
        self.rcfg = rcfg
        nets = list(rcfg.get("allowed_ips") or [])
        if rcfg.get("network") == "tailscale" and rcfg.get("bind") not in ("127.0.0.1", "::1", "localhost"):
            nets += TAILNET_IPS
        self.nets = [ipaddress.ip_network(n, strict=False) for n in nets]
        hdr = rcfg.get("identity_header")
        if hdr is None and rcfg.get("network") == "tailscale":
            hdr = "Tailscale-User-Login"
        self.identity_header = hdr
        self.allowed_ids = set(rcfg.get("allowed_identities") or [])
        self.origins = {self._origin(u) for u in [rcfg.get("url"), rcfg.get("app_url"), *(rcfg.get("origins") or [])] if u}
        self.fails: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    @staticmethod
    def _origin(url: str) -> str:
        u = urlparse(url)
        return f"{u.scheme}://{u.netloc}".lower()

    def network_ok(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        return addr.is_loopback or any(addr in n for n in self.nets)

    def identity(self, headers) -> tuple[bool, str | None]:
        if not self.identity_header:
            return True, None
        who = headers.get(self.identity_header)
        if not who:
            return False, None
        return (not self.allowed_ids or who in self.allowed_ids), who

    def origin_ok(self, headers) -> bool:
        origin = headers.get("Origin")
        if not origin:
            return True  # not a browser cross-site request (curl, same-origin GET)
        host = headers.get("X-Forwarded-Host") or headers.get("Host") or ""
        same = {f"https://{host}".lower(), f"http://{host}".lower()}
        return origin.lower() in self.origins or origin.lower() in same

    def locked(self, key: str) -> bool:
        with self.lock:
            hits = [t for t in self.fails.get(key, []) if t > time.time() - LOCKOUT_FOR]
            self.fails[key] = hits
            recent = [t for t in hits if t > time.time() - LOCKOUT_WINDOW]
            return len(recent) >= LOCKOUT_FAILS

    def fail(self, key: str) -> None:
        with self.lock:
            self.fails.setdefault(key, []).append(time.time())


# --------------------------------------------------------------------------- speech-to-text
class Transcriber:
    def __init__(self, model: str) -> None:
        self.model_name, self.model, self.lock = model, None, threading.Lock()

    def __call__(self, pcm: bytes, rate: int) -> str:
        import numpy as np
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError("speech-to-text needs: pip install 'notetaker[audio]'") from e
        audio = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype("float32") / 32768.0
        if rate != 16000 and len(audio):
            n = int(len(audio) * 16000 / rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype("float32")
        if len(audio) < 16000 * 0.4 or float(np.sqrt(np.mean(audio ** 2))) < 0.003:
            return ""
        with self.lock:
            if self.model is None:
                self.model = WhisperModel(self.model_name, device="auto", compute_type="int8")
            segs, _ = self.model.transcribe(audio, language="en", vad_filter=True)
            return " ".join(s.text.strip() for s in segs).strip()


# --------------------------------------------------------------------------- hub
class Hub:
    def __init__(self, cfg: dict | None = None, registry: Registry | None = None) -> None:
        self.cfg = cfg or user_config.load()
        self.root = Path(self.cfg["sessions"]).expanduser()
        self.registry = registry or Registry()
        self.live: dict[str, tuple[Session, threading.Thread]] = {}
        self.clients: dict[str, list[queue.Queue]] = {}
        self.lock = threading.Lock()
        self.transcribe = Transcriber(self.cfg["whisper_model"])
        from .storage import from_config
        self.mirror = from_config(self.cfg)
        if self.mirror:
            threading.Thread(target=self._restore, name="restore", daemon=True).start()

    def _restore(self) -> None:
        try:
            got = self.mirror.restore()
            if got:
                print(f"[storage] restored {len(got)} session(s) from the bucket", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print(f"[storage] restore failed: {e}", file=sys.stderr)

    def harnesses(self) -> list[dict]:
        rows = available_harnesses(self.cfg.get("agents"))
        default = self.cfg["agent"]
        for r in rows:
            r["default"] = r["name"] == default
            r.pop("command", None)  # don't show command lines to devices
        return rows

    def sessions(self) -> list[dict]:
        out = []
        if self.root.exists():
            for d in self.root.iterdir():
                bj = d / "board.json"
                if not bj.exists():
                    continue
                try:
                    hist = json.loads(bj.read_text()).get("history", [])
                except ValueError:
                    continue
                out.append({"name": d.name, "title": hist[-1]["board"]["title"] if hist else d.name,
                            "steps": len(hist), "updated": bj.stat().st_mtime, "live": d.name in self.live})
        for name, (s, _) in self.live.items():
            if not any(o["name"] == name for o in out):
                out.append({"name": name, "title": s.board.current.get("title") or name, "steps": 0,
                            "updated": time.time(), "live": True})
        return sorted(out, key=lambda o: (not o["live"], -o["updated"]))

    def start(self, name: str, agent_name: str | None) -> Session:
        with self.lock:
            if name in self.live:
                return self.live[name][0]
            cfg = self.cfg
            agent = make_agent(agent_name or cfg["agent"], command=None if agent_name else cfg["agent_cmd"],
                               model=cfg["model"], custom=cfg.get("agents"))
            if hasattr(agent, "available") and not agent.available():
                raise LookupError(f"harness '{agent.name}' is not installed on the Mac")
            obsidian = None
            if cfg.get("vault") or cfg.get("obsidian") == "cli":
                vault = Path(cfg["vault"]).expanduser() if cfg.get("vault") else None
                obsidian = ObsidianSink(vault, name, folder=cfg["folder"], mode=cfg["obsidian"],
                                        vault_name=cfg.get("vault_name"))
            try:
                import manim  # noqa: F401
                render = True
            except ImportError:
                render = False
            s = Session(SessionConfig(name=name, root=self.root, batch_utterances=cfg["batch"],
                                      batch_seconds=cfg["batch_seconds"], render=render,
                                      render_quality=cfg["quality"], keep_on_source_error=True), agent, obsidian)
            s.set_source_status("remote devices")
            s.listeners.append(lambda ev, n=name: self.broadcast(n, ev))
            if self.mirror:
                s.listeners.append(self.mirror.listener(name))
            t = threading.Thread(target=self._run, args=(name, s), name=f"session-{name}", daemon=True)
            self.live[name] = (s, t)
            t.start()
            return s

    def _run(self, name: str, s: Session) -> None:
        try:
            s.run(iter(threading.Event().wait, True))
        finally:
            with self.lock:
                self.live.pop(name, None)
            self.broadcast(name, {"type": "ended"})

    def stop(self, name: str) -> bool:
        live = self.live.get(name)
        if live:
            live[0].stop()
        return bool(live)

    def stop_all(self, wait: float = 60) -> None:
        for name in list(self.live):
            self.stop(name)
        end = time.time() + wait
        for _, t in list(self.live.values()):
            t.join(max(0.1, end - time.time()))

    def state(self, name: str, cols: int) -> dict:
        live = self.live.get(name)
        if live:
            st = live[0].state()
            status = live[0].status
        else:
            bj = self.root / name / "board.json"
            if not bj.exists():
                raise FileNotFoundError(name)
            pr = self.root / name / "preread.json"
            st = {"session": name, "history": [asdict(s) for s in Board.load(bj).history],
                  "preread": [{"title": d["title"], "chars": len(d["text"])}
                              for d in (json.loads(pr.read_text()) if pr.exists() else [])]}
            status = {"state": "ended"}
        hist = st["history"]
        for h in hist:
            h["layout"] = layout_board(h["board"], cols=cols)
        return {"session": name, "live": bool(live), "status": status, "history": hist,
                "preread": st.get("preread", [])}

    def broadcast(self, name: str, ev: dict) -> None:
        for q in list(self.clients.get(name, [])):
            q.put(ev)


# --------------------------------------------------------------------------- HTTP
def make_handler(hub: Hub, gate: Gate):
    class Handler(BaseHTTPRequestHandler):
        server_version = "notetaker"
        sys_version = ""

        def log_message(self, fmt, *a):  # one short line per request, never tokens
            sys.stderr.write(f"[remote] {self.address_string()} {self.command} {self.path.split('?')[0]} "
                             f"{a[1] if len(a) > 1 else ''}\n")

        # ---------------------------------------------------------- responses
        def _headers(self, status: int, ctype: str, length: int | None = None, extra: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if length is not None:
                self.send_header("Content-Length", str(length))
            for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
                self.send_header(k, v)
            origin = self.headers.get("Origin")
            if origin and origin.lower() in gate.origins:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.end_headers()

        def _json(self, obj, status: int = 200):
            body = json.dumps(obj).encode()
            self._headers(status, "application/json", len(body))
            self.wfile.write(body)

        def _err(self, status: int, msg: str):
            self._json({"error": msg}, status)

        def _static(self, rel: str):
            rel = rel or "index.html"
            path = (APP_DIR / rel).resolve()
            if APP_DIR.resolve() not in path.parents or not path.is_file():
                return self._err(404, "not found")
            ctype = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css",
                     ".svg": "image/svg+xml", ".webmanifest": "application/manifest+json",
                     ".png": "image/png"}.get(path.suffix, "application/octet-stream")
            data = path.read_bytes()
            self._headers(200, ctype, len(data))
            self.wfile.write(data)

        def _body(self, limit: int) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise OverflowError
            return self.rfile.read(n) if n else b""

        # ---------------------------------------------------------- checks
        def _client_key(self) -> str:
            return f"{self.client_address[0]}|{self.headers.get(gate.identity_header or '-', '')}"

        def _guard(self, need_device: bool = True):
            """Returns (device_id, device, identity) or None after sending an error."""
            if not gate.network_ok(self.client_address[0]):
                self._err(403, "not on an allowed network")
                return None
            key = self._client_key()
            if gate.locked(key):
                self._err(429, "too many failed attempts; try again later")
                return None
            ok, who = gate.identity(self.headers)
            if not ok:
                gate.fail(key)
                self._err(403, "identity not allowed (open this through your private network)")
                return None
            if not gate.origin_ok(self.headers):
                self._err(403, "origin not allowed")
                return None
            if not need_device:
                return None, None, who
            auth = self.headers.get("Authorization", "")
            found = hub.registry.check(auth[7:]) if auth.startswith("Bearer ") else None
            if not found:
                gate.fail(key)
                self._err(401, "this device is not registered (pair it from the Mac)")
                return None
            if found[1].get("identity") and who and found[1]["identity"] != who:
                gate.fail(key)
                self._err(403, "this device was registered by someone else")
                return None
            return found[0], found[1], who

        # ---------------------------------------------------------- routes
        def do_OPTIONS(self):  # noqa: N802
            if not gate.origin_ok(self.headers) or not gate.network_ok(self.client_address[0]):
                return self._err(403, "forbidden")
            self._headers(204, "text/plain", 0, {
                "Access-Control-Allow-Methods": "GET, POST, DELETE",
                "Access-Control-Allow-Headers": "Authorization, Content-Type",
                "Access-Control-Max-Age": "600"})

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            path, qs = u.path, parse_qs(u.query)
            if not path.startswith("/api/") and path != "/healthz":
                if not gate.network_ok(self.client_address[0]):
                    return self._err(403, "not on an allowed network")
                return self._static(path.lstrip("/"))
            if path == "/healthz":  # for uptime monitors: says nothing about the data
                if not gate.network_ok(self.client_address[0]):
                    return self._err(403, "not on an allowed network")
                return self._json({"ok": True, "live_sessions": len(hub.live)})
            if path == "/api/hello":
                if self._guard(need_device=False) is None:
                    return
                return self._json({"hub": "notetaker", "name": socket.gethostname().split(".")[0]})
            g = self._guard()
            if g is None:
                return
            dev_id, dev, _who = g
            if path == "/api/me":
                return self._json({"id": dev_id, "name": dev["name"], "hub": socket.gethostname().split(".")[0]})
            if path == "/api/harnesses":
                return self._json(hub.harnesses())
            if path == "/api/sessions":
                return self._json(hub.sessions())
            m = re.match(r"^/api/sessions/([^/]+)/(state|events|markdown)$", path)
            if not m:
                return self._err(404, "not found")
            name, what = _name(m.group(1)), m.group(2)
            if not name:
                return self._err(400, "bad session name")
            if what == "state":
                try:
                    return self._json(hub.state(name, cols=1 if qs.get("cols") == ["1"] else 3))
                except FileNotFoundError:
                    return self._err(404, "no such session")
            if what == "markdown":
                try:
                    st = hub.state(name, cols=3)
                except FileNotFoundError:
                    return self._err(404, "no such session")
                hist = st["history"]
                md = board_markdown(hist[-1]["board"], name, len(hist)) if hist else f"# {name}\n"
                body = md.encode()
                return self._headers(200, "text/markdown; charset=utf-8", len(body)) or self.wfile.write(body)
            return self._events(name)

        def _events(self, name: str):
            q: queue.Queue = queue.Queue()
            hub.clients.setdefault(name, []).append(q)
            self._headers(200, "text/event-stream", extra={"X-Accel-Buffering": "no"})
            try:
                while True:
                    try:
                        ev = q.get(timeout=15)
                        if ev.get("type") == "step":
                            ev = dict(ev, step=dict(ev["step"], layout=layout_board(ev["step"]["board"], cols=1)))
                        self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.clients.get(name, []).remove(q) if q in hub.clients.get(name, []) else None

        def do_DELETE(self):  # noqa: N802
            g = self._guard()
            if g is None:
                return
            if urlparse(self.path).path == "/api/me":
                hub.registry.revoke(g[0])
                return self._json({"ok": True})
            self._err(404, "not found")

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            path, qs = u.path, parse_qs(u.query)
            if path == "/api/pair":
                g = self._guard(need_device=False)
                if g is None:
                    return
                try:
                    body = json.loads(self._body(MAX_JSON) or b"{}")
                    dev_id, token = hub.registry.redeem(str(body.get("code", "")), str(body.get("device") or ""), g[2])
                except PermissionError as e:
                    gate.fail(self._client_key())
                    return self._err(403, str(e))
                except (ValueError, OverflowError):
                    return self._err(400, "bad request")
                print(f"[remote] registered device {dev_id} ({body.get('device')})", file=sys.stderr)
                return self._json({"id": dev_id, "token": token, "hub": socket.gethostname().split(".")[0]})
            g = self._guard()
            if g is None:
                return
            dev_id, dev, _who = g
            try:
                if path == "/api/sessions":
                    body = json.loads(self._body(MAX_DOC * 4) or b"{}")
                    name = _name(body.get("name") or time.strftime("%Y-%m-%d %H%M"))
                    if not name:
                        return self._err(400, "use letters, digits, spaces, dots, dashes")
                    harness = body.get("harness") or None
                    if harness and harness not in {h["name"] for h in hub.harnesses()}:
                        return self._err(400, "unknown harness")
                    docs = body.get("preread") or []
                    if not isinstance(docs, list) or len(docs) > 20:
                        return self._err(400, "preread must be a list of up to 20 {title, text}")
                    s = hub.start(name, harness)
                    for d in docs:
                        s.add_preread(str(d.get("title") or "document"), str(d.get("text") or ""))
                    return self._json({"name": name, "preread": len(s.preread)})
                m = re.match(r"^/api/sessions/([^/]+)/(stop|utterance|audio|preread)$", path)
                if not m or not _name(m.group(1)):
                    return self._err(404, "not found")
                name, what = _name(m.group(1)), m.group(2)
                live = hub.live.get(name)
                if what == "stop":
                    return self._json({"stopped": hub.stop(name)})
                if not live:
                    return self._err(409, "session is not running (start it again)")
                if what == "preread":
                    body = json.loads(self._body(MAX_DOC) or b"{}")
                    text = str(body.get("text") or "").strip()
                    if not text:
                        return self._err(400, "empty document")
                    doc = live[0].add_preread(str(body.get("title") or "document"), text)
                    return self._json({"title": doc["title"], "chars": len(doc["text"]), "count": len(live[0].preread)})
                speaker = (qs.get("speaker", [None])[0] or dev["name"])[:40]
                if what == "utterance":
                    body = json.loads(self._body(MAX_JSON) or b"{}")
                    text = str(body.get("text", "")).strip()[:2000]
                    if text:
                        live[0].feed({"speaker": str(body.get("speaker") or speaker)[:40], "text": text,
                                      "ts": time.time()})
                    return self._json({"ok": True})
                rate = int(qs.get("rate", ["16000"])[0])
                if not 8000 <= rate <= 48000:
                    return self._err(400, "bad sample rate")
                text = hub.transcribe(self._body(MAX_AUDIO), rate)
                if text:
                    live[0].feed({"speaker": speaker, "text": text, "ts": time.time()})
                return self._json({"text": text})
            except OverflowError:
                return self._err(413, "too large")
            except (ValueError, KeyError):
                return self._err(400, "bad request")
            except LookupError as e:
                return self._err(400, str(e))
            except RuntimeError as e:
                return self._err(501, str(e))

    return Handler


def _name(raw: str) -> str | None:
    from urllib.parse import unquote
    n = unquote(str(raw)).strip()
    return n if NAME_RX.match(n) and ".." not in n else None


def serve(hub: Hub | None = None, rcfg: dict | None = None) -> ThreadingHTTPServer:
    hub = hub or Hub()
    rcfg = rcfg or hub.cfg["remote"]
    gate = Gate(rcfg)
    httpd = ThreadingHTTPServer((rcfg["bind"], int(rcfg["port"])), make_handler(hub, gate))
    httpd.daemon_threads = True
    if rcfg.get("tls_cert"):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(os.path.expanduser(rcfg["tls_cert"]), os.path.expanduser(rcfg["tls_key"]))
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    httpd.hub = hub  # type: ignore[attr-defined]
    return httpd


def pairing_link(cfg: dict, code: str) -> str:
    r = cfg["remote"]
    hub_url = (r.get("url") or f"http://127.0.0.1:{r['port']}").rstrip("/")
    app = (r.get("app_url") or hub_url).rstrip("/")
    return f"{app}/#hub={quote(hub_url, safe='')}&code={code}"
