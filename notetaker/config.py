"""User config shared by the CLI and the menu-bar app.

Lives at ~/.notetaker/config.json (override with NOTETAKER_CONFIG). Written by
install.sh; every key is optional and command-line flags always win.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

HOME = Path(os.environ.get("NOTETAKER_HOME", Path.home() / ".notetaker"))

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
}


def config_path() -> Path:
    return Path(os.environ.get("NOTETAKER_CONFIG", HOME / "config.json"))


def load() -> dict:
    cfg = dict(DEFAULTS)
    p = config_path()
    if p.exists():
        try:
            cfg.update({k: v for k, v in json.loads(p.read_text()).items() if v is not None})
        except json.JSONDecodeError as e:
            raise SystemExit(f"{p} is not valid JSON: {e}")
    return cfg


def save(cfg: dict) -> Path:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2) + "\n")
    return p
