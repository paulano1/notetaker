"""Local viewer server (127.0.0.1 only): static viewer, session state, live SSE.

GET  /                 viewer
GET  /api/state        full history + renders + status
GET  /events           server-sent events (utterance | step | render | status)
GET  /files/<path>     frames/clips from the session directory
POST /api/utterance    {"speaker","text"} – inject speech from any other tool
"""

from __future__ import annotations

import json
import mimetypes
import queue
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .session import Session

VIEWER = Path(__file__).parent / "viewer"


def serve(session: Session, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    clients: list[queue.Queue] = []
    lock = threading.Lock()

    def broadcast(event: dict) -> None:
        with lock:
            for q in clients:
                q.put(event)

    session.listeners.append(broadcast)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def _send(self, body: bytes, ctype: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, path: Path) -> None:
            if not path.is_file():
                return self._send(b"not found", "text/plain", 404)
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            data = path.read_bytes()
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):  # video seeking in Safari/Chrome
                a, _, b = rng[6:].partition("-")
                start = int(a or 0)
                end = int(b) if b else len(data) - 1
                chunk = data[start:end + 1]
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self._send(data, ctype)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                return self._file(VIEWER / "index.html")
            if path.startswith("/viewer/"):
                return self._file(VIEWER / Path(path[8:]).name)
            if path == "/api/state":
                return self._send(json.dumps(session.state()).encode(), "application/json")
            if path.startswith("/files/"):
                root = session.cfg.dir.resolve()
                target = (root / path[7:]).resolve()
                if root not in target.parents:
                    return self._send(b"forbidden", "text/plain", 403)
                return self._file(target)
            if path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                q: queue.Queue = queue.Queue()
                with lock:
                    clients.append(q)
                try:
                    while True:
                        try:
                            ev = q.get(timeout=15)
                            self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with lock:
                        clients.remove(q)
                return
            self._send(b"not found", "text/plain", 404)

        def do_POST(self):  # noqa: N802
            if self.path != "/api/utterance":
                return self._send(b"not found", "text/plain", 404)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                text = str(body["text"]).strip()
            except (ValueError, KeyError):
                return self._send(b'{"error":"need text"}', "application/json", 400)
            if text:
                session.feed({"speaker": body.get("speaker") or None, "text": text, "ts": time.time()})
            self._send(b'{"ok":true}', "application/json")

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, name="http", daemon=True).start()
    return httpd
