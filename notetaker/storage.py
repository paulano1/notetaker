"""Durable storage for sessions.

Sessions always live in a local folder (`sessions` in config.json); point it at any disk you
trust: the Mac's drive, an external disk, a NAS mount. Optionally mirror every session to an
S3-compatible bucket (AWS S3, Cloudflare R2, Backblaze B2, MinIO, …) so boards survive the host:

    "storage": {"s3": {"bucket": "my-notes", "prefix": "notetaker/", "endpoint_url": null, "region": null}}

Credentials are never stored by notetaker: boto3 reads them from the usual places (AWS_* environment
variables, ~/.aws/credentials, an instance role). Device registrations are never uploaded.

Uploads happen in the background a moment after each board step or clip, and only for files that
changed. On start, sessions that exist in the bucket but not on this disk are restored.
"""

from __future__ import annotations

import hashlib
import sys
import threading
import time
from pathlib import Path

SKIP = {".tmp"}


class S3Mirror:
    def __init__(self, root: Path, bucket: str, prefix: str = "notetaker/", client=None, **client_kw) -> None:
        if client is None:
            try:
                import boto3
            except ImportError as e:
                raise SystemExit("S3 storage needs boto3: pip install 'notetaker[s3]'") from e
            client = boto3.client("s3", **{k: v for k, v in client_kw.items() if v})
        self.s3, self.root, self.bucket = client, Path(root), bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self.sent: dict[str, str] = {}
        self.pending: set[str] = set()
        self.lock = threading.Lock()
        self.timer: threading.Timer | None = None

    # ------------------------------------------------------------------ upload
    def _files(self, session: str):
        d = self.root / session
        for p in sorted(d.rglob("*")):
            rel = p.relative_to(d).parts
            # hidden folders are scratch space (e.g. .manim render caches), not part of the session
            if p.is_file() and p.suffix not in SKIP and not any(x.startswith(".") for x in rel):
                yield p

    def push(self, session: str) -> int:
        n = 0
        for p in self._files(session):
            rel = p.relative_to(self.root).as_posix()
            digest = hashlib.md5(p.read_bytes()).hexdigest()
            if self.sent.get(rel) == digest:
                continue
            self.s3.upload_file(str(p), self.bucket, self.prefix + rel)
            self.sent[rel] = digest
            n += 1
        return n

    def schedule(self, session: str, delay: float = 2.0) -> None:
        """Debounced background upload: bursts of events become one upload."""
        with self.lock:
            self.pending.add(session)
            if self.timer is None:
                self.timer = threading.Timer(delay, self._flush)
                self.timer.daemon = True
                self.timer.start()

    def _flush(self) -> None:
        with self.lock:
            todo, self.pending, self.timer = self.pending, set(), None
        for s in todo:
            for attempt in range(3):
                try:
                    self.push(s)
                    break
                except Exception as e:  # noqa: BLE001 - storage outages must not stop the meeting
                    print(f"[storage] upload of {s} failed ({e}); retrying", file=sys.stderr)
                    time.sleep(2 * (attempt + 1))

    def listener(self, session: str):
        def on_event(ev: dict) -> None:
            if ev.get("type") in ("step", "render", "status") and (ev.get("type") != "status"
                                                                   or ev["status"].get("state") == "done"):
                self.schedule(session)
        return on_event

    # ------------------------------------------------------------------ restore
    def restore(self) -> list[str]:
        """Download sessions that are in the bucket but missing locally."""
        restored: set[str] = set()
        token = None
        while True:
            kw = {"Bucket": self.bucket, "Prefix": self.prefix}
            if token:
                kw["ContinuationToken"] = token
            page = self.s3.list_objects_v2(**kw)
            for obj in page.get("Contents", []):
                rel = obj["Key"][len(self.prefix):]
                if not rel or ".." in Path(rel).parts:
                    continue
                session = rel.split("/", 1)[0]
                if (self.root / session / "board.json").exists() and session not in restored:
                    continue
                dest = self.root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                self.s3.download_file(self.bucket, obj["Key"], str(dest))
                restored.add(session)
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
        return sorted(restored)


def from_config(cfg: dict, client=None) -> S3Mirror | None:
    s3 = ((cfg.get("storage") or {}).get("s3") or {})
    if not s3.get("bucket"):
        return None
    return S3Mirror(Path(cfg["sessions"]).expanduser(), s3["bucket"], s3.get("prefix") or "notetaker/", client=client,
                    endpoint_url=s3.get("endpoint_url"), region_name=s3.get("region"))
