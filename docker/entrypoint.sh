#!/bin/sh
# First start: write /data/config.json from environment variables (later edits to the file win).
set -e
if [ ! -f "$NOTETAKER_CONFIG" ]; then
  python - <<'PY'
import json, os
from notetaker import config
cfg = config.load()
cfg["sessions"] = "/data/sessions"
cfg["agent"] = os.environ.get("NOTETAKER_AGENT", "claude")
cfg["whisper_model"] = os.environ.get("NOTETAKER_WHISPER_MODEL", "base.en")
r = cfg["remote"]
r["network"] = os.environ.get("NOTETAKER_NETWORK", "tailscale")
r["url"] = os.environ.get("NOTETAKER_URL") or None
r["bind"] = os.environ.get("NOTETAKER_BIND", "127.0.0.1")
r["allowed_ips"] = [c for c in os.environ.get("NOTETAKER_ALLOW", "").split(",") if c]
r["allowed_identities"] = [c for c in os.environ.get("NOTETAKER_ALLOW_IDENTITY", "").split(",") if c]
if os.environ.get("NOTETAKER_IDENTITY_HEADER"):
    r["identity_header"] = os.environ["NOTETAKER_IDENTITY_HEADER"]
if os.environ.get("NOTETAKER_S3_BUCKET"):
    cfg["storage"]["s3"].update(bucket=os.environ["NOTETAKER_S3_BUCKET"],
                                prefix=os.environ.get("NOTETAKER_S3_PREFIX", "notetaker/"),
                                endpoint_url=os.environ.get("NOTETAKER_S3_ENDPOINT") or None,
                                region=os.environ.get("AWS_REGION") or None)
cfg["path"] = None
print("wrote", config.save(cfg))
PY
fi
exec "$@"
