"""Keep the phone hub running on this machine: starts at boot/login, restarts if it crashes.

    notetaker service install     macOS: a launchd agent · Linux: a systemd user service
    notetaker service status
    notetaker service uninstall

On Linux the service runs as your user; run `loginctl enable-linger $USER` once so it also runs
when you are not logged in (servers, NAS boxes, a Raspberry Pi).
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from . import config as user_config

LABEL = "com.notetaker.hub"


def _paths() -> dict:
    home = user_config.HOME
    return {
        "python": sys.executable,
        "home": str(home),
        "config": str(user_config.config_path()),
        "log": str(home / "logs" / "remote.log"),
        "path": user_config.load().get("path") or os.environ.get("PATH", "/usr/bin:/bin"),
    }


def _launchd_plist(p: dict) -> str:
    from xml.sax.saxutils import escape as e
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{e(p['python'])}</string><string>-m</string><string>notetaker</string><string>remote</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>{e(p['path'])}</string>
    <key>NOTETAKER_HOME</key><string>{e(p['home'])}</string>
    <key>NOTETAKER_CONFIG</key><string>{e(p['config'])}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>{e(p['log'])}</string>
  <key>StandardErrorPath</key><string>{e(p['log'])}</string>
</dict></plist>
"""


def _systemd_unit(p: dict) -> str:
    def q(v: str) -> str:
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"""[Unit]
Description=Notetaker hub (live whiteboard for your registered devices)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart={q(p['python'])} -m notetaker remote
Environment={q('PATH=' + p['path'])}
Environment={q('NOTETAKER_HOME=' + p['home'])}
Environment={q('NOTETAKER_CONFIG=' + p['config'])}
Restart=on-failure
RestartSec=5
KillSignal=SIGINT
TimeoutStopSec=90
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
"""


def main(args) -> int:
    system = platform.system()
    p = _paths()
    Path(p["log"]).parent.mkdir(parents=True, exist_ok=True)
    if system == "Darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        domain = f"gui/{os.getuid()}"
        if args.action == "install":
            plist.parent.mkdir(parents=True, exist_ok=True)
            plist.write_text(_launchd_plist(p))
            subprocess.run(["launchctl", "bootout", domain, str(plist)], capture_output=True)
            r = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
            if r.returncode != 0:
                raise SystemExit(f"launchctl failed: {r.stderr.strip()}")
            print(f"  installed {plist}; the hub now runs at login and restarts if it stops. Logs: {p['log']}")
        elif args.action == "uninstall":
            subprocess.run(["launchctl", "bootout", domain, str(plist)], capture_output=True)
            plist.unlink(missing_ok=True)
            print("  removed the hub service")
        else:
            r = subprocess.run(["launchctl", "print", f"{domain}/{LABEL}"], capture_output=True, text=True)
            state = next((ln.strip() for ln in r.stdout.splitlines() if ln.strip().startswith("state =")), None)
            print(f"  {LABEL}: {state or 'not installed'}")
        return 0
    if system == "Linux":
        if not shutil.which("systemctl"):
            raise SystemExit("systemd not found: run `notetaker remote` under your init system or use Docker (see README)")
        unit = Path.home() / ".config" / "systemd" / "user" / "notetaker-hub.service"
        ctl = ["systemctl", "--user"]
        if args.action == "install":
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(_systemd_unit(p))
            subprocess.run([*ctl, "daemon-reload"], check=True)
            subprocess.run([*ctl, "enable", "--now", "notetaker-hub.service"], check=True)
            print(f"  installed {unit}. To keep it running while you are logged out: loginctl enable-linger $USER")
        elif args.action == "uninstall":
            subprocess.run([*ctl, "disable", "--now", "notetaker-hub.service"], capture_output=True)
            unit.unlink(missing_ok=True)
            subprocess.run([*ctl, "daemon-reload"], capture_output=True)
            print("  removed the hub service")
        else:
            subprocess.run([*ctl, "status", "--no-pager", "notetaker-hub.service"])
        return 0
    raise SystemExit(f"no service support for {system}: run `notetaker remote` yourself or use Docker")


def restart_if_installed() -> bool:
    """Apply new settings to a running hub service. Returns True if one was restarted."""
    system = platform.system()
    if system == "Darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        if plist.exists():
            return subprocess.run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABEL}"],
                                  capture_output=True).returncode == 0
    elif system == "Linux" and shutil.which("systemctl"):
        unit = Path.home() / ".config" / "systemd" / "user" / "notetaker-hub.service"
        if unit.exists():
            return subprocess.run(["systemctl", "--user", "restart", "notetaker-hub.service"],
                                  capture_output=True).returncode == 0
    return False
