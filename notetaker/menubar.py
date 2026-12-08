"""macOS menu-bar app: start/stop sessions and open boards from the top bar.

    notetaker menubar          (install.sh makes ~/Applications/Notetaker.app run this)

The app is a thin controller: it starts `notetaker run` / `notetaker view` as
child processes with settings from ~/.notetaker/config.json and opens the
viewer in your browser. Logs go to ~/.notetaker/logs/.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

from . import config as user_config

IDLE, LIVE, BUSY = "✎", "◉ ✎", "… ✎"


def _sessions(root: Path) -> list[Path]:
    if not root.exists():
        return []
    def ok(d: Path) -> bool:
        try:
            with open(d / "board.json") as fh:
                return '"version": 2' in fh.read(64)
        except OSError:
            return False
    dirs = [d for d in root.iterdir() if ok(d)]
    return sorted(dirs, key=lambda d: (d / "board.json").stat().st_mtime, reverse=True)


def _title_of(d: Path) -> str:
    try:
        hist = json.loads((d / "board.json").read_text())["history"]
        t = hist[-1]["board"]["title"] if hist else d.name
    except (OSError, KeyError, ValueError, IndexError):
        t = d.name
    return f"{t[:40]}  ·  {d.name}"


def main() -> None:
    try:
        import rumps
    except ImportError:
        raise SystemExit("The menu-bar app needs macOS and rumps: pip install 'notetaker[mac]'")

    class App(rumps.App):
        def __init__(self) -> None:
            super().__init__("Notetaker", title=IDLE, quit_button=None)
            self.cfg = user_config.load()
            if self.cfg.get("path"):
                os.environ["PATH"] = self.cfg["path"]
            self.home = user_config.HOME
            (self.home / "logs").mkdir(parents=True, exist_ok=True)
            self.live: subprocess.Popen | None = None
            self.live_name: str | None = None
            self.viewer: subprocess.Popen | None = None
            self.recent = rumps.MenuItem("Recent boards")
            self.menu = [
                rumps.MenuItem("Start listening (microphone)", callback=self.start_mic, key="l"),
                rumps.MenuItem("Start typed session (browser)", callback=self.start_typed),
                rumps.MenuItem("Stop session", callback=self.stop),
                None,
                rumps.MenuItem("Open live board", callback=self.open_live, key="b"),
                rumps.MenuItem("Open notes in Obsidian", callback=self.open_obsidian),
                self.recent,
                None,
                rumps.MenuItem("Settings…", callback=self.settings),
                rumps.MenuItem("Show logs", callback=lambda _: subprocess.run(["open", str(self.home / "logs")])),
                rumps.MenuItem("Quit Notetaker", callback=self.quit, key="q"),
            ]
            self.refresh_recent()
            rumps.Timer(self.tick, 2).start()

        # ---------------------------------------------------------- helpers
        def notetaker(self, *args: str, log: str) -> subprocess.Popen:
            fh = open(self.home / "logs" / log, "a")
            fh.write(f"\n--- {time.ctime()} notetaker {' '.join(args)}\n")
            fh.flush()
            return subprocess.Popen([sys.executable, "-m", "notetaker", *args], stdout=fh, stderr=subprocess.STDOUT,
                                    start_new_session=True)

        def url(self, port: int) -> str:
            return f"http://127.0.0.1:{port}/"

        def tick(self, _=None) -> None:
            running = self.live is not None and self.live.poll() is None
            if self.live is not None and not running:
                code = self.live.returncode
                self.live = None
                self.refresh_recent()
                if code not in (0, -2, 130):
                    rumps.notification("Notetaker", "Session ended with an error", "See Show logs → live.log")
            self.title = LIVE if running else IDLE
            self.menu["Stop session"].set_callback(self.stop if running else None)
            self.menu["Open live board"].set_callback(self.open_live if running else None)

        def refresh_recent(self) -> None:
            if self.recent._menu is not None:
                self.recent.clear()
            items = _sessions(Path(self.cfg["sessions"]).expanduser())[:12]
            if not items:
                self.recent.add(rumps.MenuItem("No sessions yet"))
            for d in items:
                self.recent.add(rumps.MenuItem(_title_of(d), callback=lambda _s, n=d.name: self.view(n)))

        # ---------------------------------------------------------- actions
        def _start(self, source: str) -> None:
            if self.live and self.live.poll() is None:
                rumps.alert("A session is already running", "Stop it first from the menu.")
                return
            self.cfg = user_config.load()
            win = rumps.Window("What's this conversation about? (used as the session name)", "New session",
                               default_text=time.strftime("%Y-%m-%d %H%M"), ok="Start", cancel="Cancel",
                               dimensions=(320, 24))
            resp = win.run()
            if not resp.clicked:
                return
            name = "".join(c if c.isalnum() or c in "-_ " else "-" for c in resp.text.strip()).strip() or \
                time.strftime("%Y-%m-%d %H%M")
            self.live_name = name
            self.live = self.notetaker("run", source, "--name", name, "--open", log="live.log")
            self.title = BUSY
            rumps.notification("Notetaker", f"Session “{name}” started",
                               "Listening…" if source == "mic" else "Type into the board page")

        def start_mic(self, _) -> None:
            self._start("mic")

        def start_typed(self, _) -> None:
            self._start("browser")

        def stop(self, _=None) -> None:
            if self.live and self.live.poll() is None:
                self.live.send_signal(signal.SIGINT)  # graceful: finishes the last batch
                self.title = BUSY
                rumps.notification("Notetaker", "Stopping…", "Finishing the last notes and renders")

        def open_live(self, _) -> None:
            webbrowser.open(self.url(self.cfg["port"]))

        def view(self, name: str) -> None:
            if self.viewer and self.viewer.poll() is None:
                self.viewer.terminate()
                self.viewer.wait(timeout=5)
            self.viewer = self.notetaker("view", name, log="viewer.log")
            time.sleep(0.8)
            webbrowser.open(self.url(self.cfg["port"] + 1))

        def open_obsidian(self, _) -> None:
            vault = self.cfg.get("vault")
            name = self.cfg.get("vault_name") or (Path(vault).name if vault else None)
            if not name:
                rumps.alert("No Obsidian vault configured", "Set \"vault\" in Settings….")
                return
            latest = self.live_name or next((d.name for d in _sessions(Path(self.cfg["sessions"]).expanduser())), None)
            q = {"vault": name}
            if latest:
                q["file"] = f"{self.cfg['folder']}/{latest}/{latest} – board"
            subprocess.run(["open", "obsidian://open?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)])

        def settings(self, _) -> None:
            p = user_config.config_path()
            if not p.exists():
                user_config.save(self.cfg)
            subprocess.run(["open", "-t", str(p)])
            rumps.notification("Notetaker", "Settings opened", "Changes apply to the next session.")

        def quit(self, _) -> None:
            self.stop()
            for p in (self.live, self.viewer):
                if p and p.poll() is None:
                    try:
                        p.wait(timeout=20 if p is self.live else 2)
                    except subprocess.TimeoutExpired:
                        p.kill()
            rumps.quit_application()

    App().run()


if __name__ == "__main__":
    main()
