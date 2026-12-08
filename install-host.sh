#!/usr/bin/env bash
# Install a Notetaker hub on any Linux or macOS machine you own (server, NAS, Raspberry Pi, Mac):
#
#   curl -fsSL https://raw.githubusercontent.com/paulano1/notetaker/main/install-host.sh | bash
#   (or from a clone: ./install-host.sh [--no-service] [--data /mnt/nas/notetaker])
#
# It creates ~/.notetaker/venv, installs the hub (speech-to-text included), and registers a service that
# keeps it running. Nothing is exposed until you choose a network with `notetaker remote setup …`.
set -euo pipefail
REPO_URL="${NOTETAKER_REPO:-https://github.com/paulano1/notetaker.git}"
HOME_DIR="${NOTETAKER_HOME:-$HOME/.notetaker}"
SERVICE=1 DATA=""
while [ $# -gt 0 ]; do
  case "$1" in
    --no-service) SERVICE=0; shift ;;
    --data) DATA="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m!!\033[0m %s\n' "$*" >&2; exit 1; }

PY=""
for c in python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then PY="$c"; break; fi
done
[ -n "$PY" ] || die "Python 3.10+ is required (apt install python3 python3-venv / brew install python@3.12)"
command -v ffmpeg >/dev/null || say "note: ffmpeg is not installed (only needed for Manim clips: apt install ffmpeg / brew install ffmpeg)"

SRC="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -z "$SRC" ] || [ ! -f "$SRC/pyproject.toml" ]; then
  SRC="$HOME_DIR/src"
  say "Fetching notetaker into $SRC"
  if [ -d "$SRC/.git" ]; then git -C "$SRC" pull --ff-only -q; else git clone -q --depth 1 "$REPO_URL" "$SRC"; fi
fi

say "Creating $HOME_DIR/venv"
mkdir -p "$HOME_DIR/logs"
"$PY" -m venv "$HOME_DIR/venv"
"$HOME_DIR/venv/bin/pip" install -q --upgrade pip
say "Installing the hub (this downloads speech-to-text libraries)"
"$HOME_DIR/venv/bin/pip" install -q "$SRC[host,s3]"
mkdir -p "$HOME/.local/bin" && ln -sf "$HOME_DIR/venv/bin/notetaker" "$HOME/.local/bin/notetaker"

if [ -n "$DATA" ]; then
  mkdir -p "$DATA"
  "$HOME_DIR/venv/bin/python" - "$DATA" <<'PY'
import sys
from notetaker import config
cfg = config.load(); cfg["sessions"] = sys.argv[1]; print("   sessions:", sys.argv[1], "→", config.save(cfg))
PY
fi
"$HOME_DIR/venv/bin/python" - "$PATH" <<'PY'
import sys
from notetaker import config
cfg = config.load()
cfg["path"] = cfg.get("path") or sys.argv[1]
config.save(cfg)
PY

"$HOME_DIR/venv/bin/notetaker" agents || true
[ "$SERVICE" = 1 ] && "$HOME_DIR/venv/bin/notetaker" service install

cat <<MSG

Done. Next:
  1. Make sure a facilitator is installed and logged in on this machine (e.g. \`claude\` → log in).
  2. Choose how your devices reach this hub:
       notetaker remote setup tailscale --only-me
       notetaker remote setup custom --url https://notes.example.lan --identity-header X-Forwarded-User
  3. notetaker remote pair      # open the link / scan the QR code on your phone
MSG
