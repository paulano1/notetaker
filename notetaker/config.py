"""User config shared by the CLI and the menu-bar app.

Lives at ~/.notetaker/config.json (override with NOTETAKER_CONFIG). Written by
install.sh; every key is optional and command-line flags always win.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path(os.environ.get("NOTETAKER_HOME", Path.home() / ".notetaker")).expanduser()

DEFAULTS = {
    "agent": "auto",            # claude | codex | gemini | ollama | heuristic | auto
    "agent_cmd": None,          # custom command instead of a preset
    "model": "llama3.1",        # for the ollama preset
    "vault": None,              # Obsidian vault folder
    "vault_name": None,         # vault name for the obsidian CLI
    "obsidian": "auto",
    "folder": "Whiteboard",
    "mics": ["Me=default"],     # NAME=DEVICE per person
    "whisper_model": "base.en",
    "sessions": str(HOME / "sessions"),
    "port": 8765,
    "quality": "low_quality",
    "batch": 4,
    "batch_seconds": 20,
    "path": None,               # PATH to use when launched from the menu bar (Finder gives a minimal one)
    "agents": {},
    "storage": {"s3": {"bucket": None, "prefix": "notetaker/", "endpoint_url": None, "region": None}},               # extra harnesses: {"devin": {"cmd": "devin -p {prompt}"}} (see agents.harnesses)
    # ---- phone remote (notetaker remote): registered devices drive the Mac over a private network
    "remote": {
        "network": None,         # "tailscale" | "custom" (set by `notetaker remote setup ...`)
        "bind": "127.0.0.1",     # keep loopback behind tailscale serve / a reverse proxy
        "port": 8770,
        "url": None,             # how devices reach the hub, e.g. https://mac.tail1234.ts.net
        "app_url": None,         # the phone app (e.g. your Vercel deployment); defaults to `url`
        "origins": [],           # extra web origins allowed to call the hub
        "allowed_ips": [],       # CIDRs allowed to connect directly (custom networks, when bind is not loopback)
        "identity_header": None, # header set by your proxy with the user's identity (Tailscale-User-Login…)
        "allowed_identities": [],# if set, only these identities (e.g. you@github) may use the hub
        "tls_cert": None,        # serve HTTPS directly (custom networks without a TLS proxy)
        "tls_key": None,
        "autostart": False,      # menu-bar app starts the hub on launch
    },
}


def config_path() -> Path:
    return Path(os.environ.get("NOTETAKER_CONFIG", HOME / "config.json"))


def load() -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    p = config_path()
    if p.exists():
        try:
            data = json.loads(p.read_text())
            cfg.update({k: v for k, v in data.items() if v is not None and k not in ("remote", "storage")})
            s3 = ((data.get("storage") or {}).get("s3") or {})
            cfg["storage"] = {"s3": {**DEFAULTS["storage"]["s3"], **s3}}
            cfg["remote"] = {**DEFAULTS["remote"], **{k: v for k, v in (data.get("remote") or {}).items()}}
        except json.JSONDecodeError as e:
            raise SystemExit(f"{p} is not valid JSON: {e}")
    return cfg


def save(cfg: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2) + "\n")
    return p
