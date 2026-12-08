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

IDLE, LIVE, BUSY = "", "●", "…"   # shown next to the icon
# the venv interpreter (the app bundle runs its own copy of Python so macOS knows it as "Notetaker")
PY = os.environ.get("NOTETAKER_PYTHON") or sys.executable
ICON = str(Path(__file__).with_name("menubar-icon.png"))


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


def _front() -> None:
    """Menu-bar (LSUIElement) apps are never active, so dialogs open behind other windows unless we activate."""
    try:
        from AppKit import NSApplication
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
    except Exception:  # noqa: BLE001
        pass


def _notify(title: str, subtitle: str, message: str) -> None:
    try:
        import rumps
        rumps.notification(title, subtitle, message)
    except Exception:  # noqa: BLE001 - notifications are best effort
        pass


def _log_tail(path: Path, n: int = 6) -> str:
    try:
        lines = [ln for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
    except OSError:
        return ""
    for i in range(len(lines) - 1, -1, -1):  # only the last run
        if lines[i].startswith("--- "):
            lines = lines[i + 1:]
            break
    return "\n".join(lines[-n:])[-900:]


def main() -> None:
    try:
        import rumps
    except ImportError:
        raise SystemExit("The menu-bar app needs macOS and rumps: pip install 'notetaker[mac]'")

    class App(rumps.App):
        def __init__(self) -> None:
            super().__init__("Notetaker", title=IDLE, icon=ICON, template=True, quit_button=None)
            self.cfg = user_config.load()
            if self.cfg.get("path"):
                os.environ["PATH"] = self.cfg["path"]
            self.home = user_config.HOME
            (self.home / "logs").mkdir(parents=True, exist_ok=True)
            self.live: subprocess.Popen | None = None
            self.live_name: str | None = None
            self.viewer: subprocess.Popen | None = None
            self.recent = rumps.MenuItem("Recent boards")
            self.hub: subprocess.Popen | None = None
            self.remote_menu = rumps.MenuItem("Phone remote")
            self.remote_toggle = rumps.MenuItem("Start phone hub", callback=self.toggle_hub)
            self.remote_menu.add(self.remote_toggle)
            self.remote_menu.add(rumps.MenuItem("Pair a device…", callback=self.pair))
            self.devices_menu = rumps.MenuItem("Registered devices")
            self.remote_menu.add(self.devices_menu)
            self.remote_menu.add(rumps.MenuItem("Set up Tailscale access…", callback=self.setup_tailscale))
            self.remote_menu.add(rumps.MenuItem("Open phone app on this Mac", callback=self.open_hub))
            self.menu = [
                rumps.MenuItem("Start listening (microphone)", callback=self.start_mic, key="l"),
                rumps.MenuItem("Start typed session (browser)", callback=self.start_typed),
                rumps.MenuItem("Stop session", callback=self.stop),
                None,
                rumps.MenuItem("Open live board", callback=self.open_live, key="b"),
                rumps.MenuItem("Open notes in Obsidian", callback=self.open_obsidian),
                self.recent,
                None,
                self.remote_menu,
                None,
                rumps.MenuItem("Settings…", callback=self.settings),
                rumps.MenuItem("Show logs", callback=lambda _: subprocess.run(["open", str(self.home / "logs")])),
                rumps.MenuItem("Quit Notetaker", callback=self.quit, key="q"),
            ]
            self.refresh_recent()
            self.refresh_devices()
            if self.cfg["remote"].get("autostart"):
                self.toggle_hub()
            rumps.Timer(self.tick, 2).start()
            self._watch_visibility()

        # ---------------------------------------------------------- menu-bar visibility
        def _watch_visibility(self) -> None:
            """macOS can refuse a menu-bar item (e.g. to an app it doesn't recognise yet, or one switched off in
            System Settings → Menu Bar). Check once the app has settled, on the main run loop, and if the item
            never got a place, fall back to a Dock icon carrying the same menu so Notetaker stays reachable."""
            from Foundation import NSObject, NSTimer

            app = self

            class _Check(NSObject):
                def fire_(self, _t):
                    app._check_visible()

            self._check_target = _Check.new()  # keep a reference: NSTimer does not retain Python objects for us
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                8.0, self._check_target, "fire:", None, False)

        def _check_visible(self) -> None:
            try:
                win = self._nsapp.nsstatusitem.button().window()
                shown = win is not None and win.frame().size.height >= 1
            except Exception:  # noqa: BLE001
                return
            print(f"[menubar] menu-bar item {'shown' if shown else 'refused by macOS: using the Dock icon'}",
                  flush=True)
            if shown:
                return
            import objc
            from AppKit import NSApplication
            nsapp = NSApplication.sharedApplication()
            menu = self._menu._menu

            def applicationDockMenu_(_self, _sender):
                return menu
            try:
                objc.classAddMethods(type(self._nsapp), [objc.selector(applicationDockMenu_, signature=b"@@:@")])
            except Exception:  # noqa: BLE001
                pass
            nsapp.setActivationPolicy_(0)  # a regular app: Dock icon, right-click for the menu
            _front()
            if rumps.alert("Notetaker is running in the Dock",
                           "macOS didn't give Notetaker a place in the menu bar, so its menu is on the Dock icon: "
                           "right-click (or Control-click) it.\n\nTo get the menu-bar icon, open System Settings → "
                           "Menu Bar and turn on Notetaker under “Allow in the Menu Bar” if it is listed.",
                           ok="Open Menu Bar Settings", cancel="OK") == 1:
                subprocess.run(["open", "x-apple.systempreferences:com.apple.ControlCenter-Settings.extension"])

        # ---------------------------------------------------------- helpers
        def _set_title(self, t: str) -> None:
            """Touch the status item only on a real change: every update is a round trip to the system menu bar."""
            if self.title != t:
                self.title = t

        def notetaker(self, *args: str, log: str) -> subprocess.Popen:
            fh = open(self.home / "logs" / log, "a")
            fh.write(f"\n--- {time.ctime()} notetaker {' '.join(args)}\n")
            fh.flush()
            return subprocess.Popen([PY, "-m", "notetaker", *args], stdout=fh, stderr=subprocess.STDOUT,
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
                    why = _log_tail(self.home / "logs" / "live.log") or "See Show logs → live.log"
                    _front()
                    if "No microphone found" in why or "not found. Input devices" in why:
                        if rumps.alert("Can't start listening", why, ok="Start typed session instead",
                                       cancel="Cancel") == 1:
                            self._launch("browser", self.live_name or time.strftime("%Y-%m-%d %H%M"))
                    else:
                        rumps.alert("Notetaker session stopped with an error", why)
                    return
            hub_up = self.hub is not None and self.hub.poll() is None
            if self.hub is not None and not hub_up:
                self.hub = None
                why = _log_tail(self.home / "logs" / "remote.log")
                _front()
                rumps.alert("Phone hub stopped", why or "See Show logs → remote.log")
            self.remote_toggle.title = "Stop phone hub" if hub_up else "Start phone hub"
            self._set_title(LIVE if running else IDLE)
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

        def refresh_devices(self) -> None:
            from .remote import Registry
            if self.devices_menu._menu is not None:
                self.devices_menu.clear()
            devs = Registry().devices()
            if not devs:
                self.devices_menu.add(rumps.MenuItem("None yet: use Pair a device…"))
            for dev_id, d in devs.items():
                seen = time.strftime("%b %d %H:%M", time.localtime(d.get("last_seen", 0)))
                self.devices_menu.add(rumps.MenuItem(f"Revoke {d['name']}  ·  last seen {seen}",
                                                     callback=lambda _s, k=dev_id, nm=d["name"]: self.revoke(k, nm)))

        # ---------------------------------------------------------- phone remote
        def _external_hub(self) -> bool:
            """A hub this app didn't start (the background service, or a terminal) is already answering."""
            import urllib.request
            try:
                port = user_config.load()["remote"]["port"]
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
                    return r.status == 200
            except Exception:
                return False

        def toggle_hub(self, _=None) -> None:
            if self.hub and self.hub.poll() is None:
                self.hub.send_signal(signal.SIGINT)
                return
            if self._external_hub():
                _notify("Notetaker", "Phone hub is already running",
                        "It runs as a background service (`notetaker service status`).")
                return
            self.cfg = user_config.load()
            self.hub = self.notetaker("remote", log="remote.log")
            r = self.cfg["remote"]
            _notify("Notetaker", "Phone hub started",
                    f"Devices connect at {r['url']}" if r.get("url") else "Only this Mac can reach it until you set up Tailscale")

        def _hub_running(self) -> bool:
            if (self.hub and self.hub.poll() is None) or self._external_hub():
                return True
            _front()
            if rumps.alert("The phone hub isn't running", "Start it now?", ok="Start", cancel="Cancel") == 1:
                self.toggle_hub()
                time.sleep(1)
                return True
            return False

        def pair(self, _) -> None:
            self.cfg = user_config.load()
            if not self.cfg["remote"].get("url"):
                _front()
                if rumps.alert("Set up network access first",
                               "Phones reach the hub through your private network. Set up Tailscale now? "
                               "(For another VPN or LAN, run `notetaker remote setup custom --url …` in a terminal.)",
                               ok="Set up Tailscale", cancel="Cancel") != 1:
                    return
                if not self.setup_tailscale():
                    return
            if not self._hub_running():
                return
            png = self.home / "remote" / "pair-qr.png"
            p = subprocess.run([PY, "-m", "notetaker", "remote", "pair", "--png", str(png)],
                               capture_output=True, text=True, timeout=30)
            link = next((ln.strip() for ln in p.stdout.splitlines() if "#hub=" in ln), "")
            if p.returncode != 0 or not link:
                _front()
                rumps.alert("Couldn't make a pairing link", (p.stderr or p.stdout)[-600:])
                return
            if png.exists():
                subprocess.run(["open", "-a", "Preview", str(png)])
            subprocess.run(["pbcopy"], input=link, text=True)
            _front()
            rumps.alert("Pair a device", "Scan the QR code with the phone's camera (or paste the link, already "
                        "copied, on the device). It works once, within 10 minutes.\n\nAfter pairing, use "
                        "Share → Add to Home Screen to install the app.")
            png.unlink(missing_ok=True)
            self.refresh_devices()

        def revoke(self, dev_id: str, name: str) -> None:
            from .remote import Registry
            _front()
            if rumps.alert(f"Revoke {name}?", "It will need a new pairing link to connect again.",
                           ok="Revoke", cancel="Cancel") == 1:
                Registry().revoke(dev_id)
                self.refresh_devices()

        def setup_tailscale(self, _=None) -> bool:
            p = subprocess.run([PY, "-m", "notetaker", "remote", "setup", "tailscale", "--only-me"],
                               capture_output=True, text=True, timeout=60)
            _front()
            if p.returncode != 0:
                rumps.alert("Tailscale setup failed", (p.stderr or p.stdout).strip()[-700:])
                return False
            self.cfg = user_config.load()
            rumps.alert("Tailscale is set up", f"Your devices on the tailnet can reach the hub at\n"
                        f"{self.cfg['remote']['url']}\n\nOnly your own Tailscale login is allowed.")
            if self.hub and self.hub.poll() is None:  # restart with the new settings
                self.hub.send_signal(signal.SIGINT)
                self.hub.wait(timeout=30)
                self.toggle_hub()
            return True

        def open_hub(self, _) -> None:
            if self._hub_running():
                r = user_config.load()["remote"]
                webbrowser.open(r.get("url") or f"http://127.0.0.1:{r['port']}/")

        # ---------------------------------------------------------- actions
        def _start(self, source: str) -> None:
            if self.live and self.live.poll() is None:
                _front()
                rumps.alert("A session is already running", "Stop it first from the menu.")
                return
            self.cfg = user_config.load()
            if source == "mic" and not self.mics_ok():
                return
            _front()
            win = rumps.Window("What's this conversation about? (used as the session name)", "New session",
                               default_text=time.strftime("%Y-%m-%d %H%M"), ok="Start", cancel="Cancel",
                               dimensions=(320, 24))
            resp = win.run()
            if not resp.clicked:
                return
            name = "".join(c if c.isalnum() or c in "-_ " else "-" for c in resp.text.strip()).strip() or \
                time.strftime("%Y-%m-%d %H%M")
            self._launch(source, name)

        def _launch(self, source: str, name: str) -> None:
            self.live_name = name
            self.live = self.notetaker("run", source, "--name", name, "--open", log="live.log")
            self._set_title(BUSY)
            _notify("Notetaker", f"Session “{name}” started",
                    "Listening…" if source == "mic" else "Type into the board page")

        def mics_ok(self) -> bool:
            """Check for a microphone before asking anything (a fresh process sees newly plugged-in devices)."""
            try:
                p = subprocess.run([PY, "-m", "notetaker", "mics", "--json"], capture_output=True,
                                   text=True, timeout=20)
                devices = json.loads(p.stdout or "null")
            except (subprocess.TimeoutExpired, ValueError):
                devices = None
            if devices is None:  # audio extra missing or PortAudio broken: let `run` report the details
                return True
            if devices:
                return True
            _front()
            if rumps.alert("No microphone found",
                           "This Mac has no audio input right now. Connect a mic or headset (or pair AirPods), "
                           "or start a typed session and type into the board page.",
                           ok="Start typed session", cancel="Cancel") == 1:
                self._start("browser")
            return False

        def start_mic(self, _) -> None:
            self._start("mic")

        def start_typed(self, _) -> None:
            self._start("browser")

        def stop(self, _=None) -> None:
            if self.live and self.live.poll() is None:
                self.live.send_signal(signal.SIGINT)  # graceful: finishes the last batch
                self._set_title(BUSY)
                _notify("Notetaker", "Stopping…", "Finishing the last notes and renders")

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
                _front()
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
            _notify("Notetaker", "Settings opened", "Changes apply to the next session.")

        def quit(self, _) -> None:
            self.stop()
            if self.hub and self.hub.poll() is None:
                self.hub.send_signal(signal.SIGINT)
            for p in (self.live, self.viewer, self.hub):
                if p and p.poll() is None:
                    try:
                        p.wait(timeout=20 if p is self.live else 2)
                    except subprocess.TimeoutExpired:
                        p.kill()
            rumps.quit_application()

    App().run()


if __name__ == "__main__":
    main()
