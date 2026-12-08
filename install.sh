#!/usr/bin/env bash
# Notetaker installer for macOS (Apple Silicon or Intel).
#
#   ./install.sh                      install + menu-bar app, ask nothing (auto-detects vault and agent)
#   ./install.sh --vault ~/Notes      use this Obsidian vault
#   ./install.sh --agent claude       claude | codex | gemini | ollama | heuristic | auto
#   ./install.sh --login              also start the menu-bar app at login
#   ./install.sh --no-audio           skip microphone transcription (faster-whisper)
#   ./install.sh --uninstall          remove the app, venv and login item (keeps sessions + config)
#
# Re-running is safe: it upgrades in place. Everything lives in ~/.notetaker and
# ~/Applications/Notetaker.app; the repo itself is installed in editable mode, so `git pull` updates it.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${NOTETAKER_HOME:-$HOME/.notetaker}"
VENV="$HOME_DIR/venv"
APP="$HOME/Applications/Notetaker.app"
PLIST="$HOME/Library/LaunchAgents/com.notetaker.menubar.plist"
VAULT="" AGENT="" LOGIN=0 AUDIO=1 UNINSTALL=0

while [ $# -gt 0 ]; do
  case "$1" in
    --vault) VAULT="$2"; shift 2 ;;
    --agent) AGENT="$2"; shift 2 ;;
    --login) LOGIN=1; shift ;;
    --no-audio) AUDIO=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31mxx\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || die "This installer is for macOS. On Linux: pip install -e '.[manim,audio]'"

if [ "$UNINSTALL" = 1 ]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
  pkill -f "notetaker menubar" 2>/dev/null || true
pkill -f "notetaker-python" 2>/dev/null || true
  rm -rf "$APP" "$PLIST" "$VENV" "$HOME/.local/bin/notetaker"
  say "Removed. Sessions and config are still in $HOME_DIR"
  exit 0
fi

# ---------------------------------------------------------------- Homebrew deps
if ! command -v brew >/dev/null 2>&1; then
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done
fi
command -v brew >/dev/null 2>&1 || die "Homebrew is required: https://brew.sh (then re-run ./install.sh)"

say "Installing system packages (python, ffmpeg, cairo, pango) with Homebrew"
brew install python@3.12 ffmpeg cairo pango pkg-config >/dev/null
PY="$(brew --prefix python@3.12)/bin/python3.12"
[ -x "$PY" ] || die "python3.12 not found after brew install"

# ---------------------------------------------------------------- Python env
say "Creating virtualenv in $VENV"
mkdir -p "$HOME_DIR"
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install -q --upgrade pip setuptools wheel
EXTRAS="manim,mac,remote"
[ "$AUDIO" = 1 ] && EXTRAS="$EXTRAS,audio"
say "Installing notetaker[$EXTRAS] (Manim takes a minute the first time)"
"$VENV/bin/python" -m pip install -q -e "$REPO[$EXTRAS]"

mkdir -p "$HOME/.local/bin"
ln -sf "$VENV/bin/notetaker" "$HOME/.local/bin/notetaker"

# ---------------------------------------------------------------- config
# PATH as seen by a login shell, so the menu-bar app finds claude/codex/ollama like your terminal does.
LOGIN_PATH="$("${SHELL:-/bin/zsh}" -lic 'printf %s "$PATH"' </dev/null 2>/dev/null | tail -n 1 || true)"
# common agent install locations that are often only reachable through a shell alias
LOGIN_PATH="${LOGIN_PATH:-$PATH}:$HOME/.claude/local:$HOME/.local/bin:$HOME/.npm-global/bin:/opt/homebrew/bin:/usr/local/bin"

if [ -z "$AGENT" ]; then
  AGENT=heuristic
  for a in claude codex gemini ollama; do
    if PATH="$LOGIN_PATH" command -v "$a" >/dev/null 2>&1; then AGENT="$a"; break; fi
  done
fi

if [ -z "$VAULT" ]; then
  # most recently opened Obsidian vault, if Obsidian is installed
  OBS="$HOME/Library/Application Support/obsidian/obsidian.json"
  if [ -f "$OBS" ]; then
    VAULT="$("$VENV/bin/python" - "$OBS" <<'PYEOF'
import json, sys
v = json.load(open(sys.argv[1])).get("vaults", {}).values()
v = sorted(v, key=lambda x: (x.get("open", False), x.get("ts", 0)), reverse=True)
print(v[0]["path"] if v else "")
PYEOF
)"
  fi
fi

say "Writing config (agent: $AGENT, vault: ${VAULT:-none})"
"$VENV/bin/python" - "$AGENT" "$VAULT" "$LOGIN_PATH" <<'PYEOF'
import sys
from notetaker import config
agent, vault, path = sys.argv[1:4]
cfg = config.load()                       # keeps any settings you already changed
cfg["agent"] = agent
if vault:
    cfg["vault"] = vault
cfg["path"] = path
print("   ", config.save(cfg))
PYEOF

# ---------------------------------------------------------------- app bundle
say "Creating $APP"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Notetaker</string>
  <key>CFBundleDisplayName</key><string>Notetaker</string>
  <key>CFBundleIdentifier</key><string>com.notetaker.menubar</string>
  <key>CFBundleVersion</key><string>0.2.0</string>
  <key>CFBundleExecutable</key><string>Notetaker</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleIconFile</key><string>Notetaker</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Notetaker transcribes your conversation locally to keep the whiteboard.</string>
</dict></plist>
PLISTEOF
# Run a copy of the interpreter from inside the bundle: macOS then knows the process as Notetaker (its own
# name, icon, microphone permission and menu-bar entry) instead of the generic "Python".
PYAPP="$("$VENV/bin/python" -c 'import os,sys; print(os.path.join(sys.base_prefix, "Resources/Python.app/Contents/MacOS/Python"))')"
SITE="$("$VENV/bin/python" -c 'import site; print(site.getsitepackages()[0])')"
if [ -x "$PYAPP" ]; then
  cp "$PYAPP" "$APP/Contents/MacOS/notetaker-python"
  RUN="\"$APP/Contents/MacOS/notetaker-python\" -c 'import site,sys,runpy; site.addsitedir(\"$SITE\"); sys.argv=[\"notetaker\",\"menubar\"]; runpy.run_module(\"notetaker\", run_name=\"__main__\")'"
else
  RUN="\"$VENV/bin/python\" -m notetaker menubar"
fi
cat > "$APP/Contents/MacOS/Notetaker" <<SHEOF
#!/bin/bash
export PATH="$LOGIN_PATH"
export NOTETAKER_PYTHON="$VENV/bin/python"
exec $RUN >> "$HOME_DIR/logs/menubar.log" 2>&1
SHEOF
chmod +x "$APP/Contents/MacOS/Notetaker"
# app icon from assets/logo-512.png
ICONSET="$(mktemp -d)/Notetaker.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$REPO/assets/logo-512.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); [ $d -le 512 ] && sips -z $d $d "$REPO/assets/logo-512.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/Notetaker.icns" 2>/dev/null || warn "could not build the app icon"
# ad-hoc signature: gives the bundle a stable identity so macOS can grant it microphone access
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || warn "could not sign $APP (microphone permission may not stick)"
mkdir -p "$HOME_DIR/logs"

if [ "$LOGIN" = 1 ]; then
  say "Starting at login"
  mkdir -p "$(dirname "$PLIST")"
  cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.notetaker.menubar</string>
  <key>ProgramArguments</key><array><string>/usr/bin/open</string><string>-a</string><string>$APP</string></array>
  <key>RunAtLoad</key><true/>
</dict></plist>
PLISTEOF
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST" || warn "could not register login item (you can add Notetaker in System Settings → General → Login Items)"
fi

# ---------------------------------------------------------------- check + launch
say "Checking"
PATH="$LOGIN_PATH" "$VENV/bin/notetaker" agents || true
[ "$AUDIO" = 1 ] && { "$VENV/bin/notetaker" mics || true; }
pkill -f "notetaker menubar" 2>/dev/null || true
pkill -f "notetaker-python" 2>/dev/null || true
open "$APP"
say "Done. Look for the Notetaker icon in the menu bar. CLI: ~/.local/bin/notetaker (config: $HOME_DIR/config.json)"
