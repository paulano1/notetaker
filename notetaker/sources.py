"""Transcript sources. Each yields utterance dicts: {"speaker", "text", "ts"}.

* stdin  – type or pipe lines like "Ana: what if ..." (great with any external
           speech-to-text tool: `whisper-stream | notetaker run --source stdin`)
* file   – replay a .txt ("Speaker: text" per line) or .jsonl transcript
* mic    – local speech-to-text with faster-whisper. Pass one `--mic NAME=DEVICE`
           per person (e.g. two USB mics, or both sides of a call routed to
           separate inputs) and each utterance is labelled by its channel, which
           is a cheap and very reliable form of speaker separation.
"""

from __future__ import annotations

import json
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Iterator

LINE = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?([^:]{1,40}):\s*(.+)$")


def parse_line(line: str) -> dict | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("{"):
        try:
            d = json.loads(line)
            return {"speaker": d.get("speaker"), "text": str(d["text"]), "ts": d.get("ts", time.time())}
        except (json.JSONDecodeError, KeyError):
            pass
    m = LINE.match(line)
    if m:
        return {"speaker": m.group(1).strip(), "text": m.group(2).strip(), "ts": time.time()}
    return {"speaker": None, "text": line, "ts": time.time()}


def stdin_source() -> Iterator[dict]:
    for line in sys.stdin:
        u = parse_line(line)
        if u:
            yield u


def file_source(path: Path, pace: float = 0.0) -> Iterator[dict]:
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        u = parse_line(line)
        if u:
            if pace:
                time.sleep(pace)
            u["ts"] = time.time()
            yield u


def mic_source(mics: list[str], model: str = "base.en", chunk_seconds: float = 6.0, language: str | None = "en") -> Iterator[dict]:
    try:
        import numpy as np
        import sounddevice as sd
        from faster_whisper import WhisperModel
    except ImportError as e:  # pragma: no cover - optional deps
        raise SystemExit(f"mic source needs the audio extra: pip install 'notetaker[audio]' ({e})")

    rate = 16000
    whisper = WhisperModel(model, device="auto", compute_type="int8")
    out: queue.Queue = queue.Queue()
    specs = []
    for spec in mics or ["Speaker=default"]:
        name, _, dev = spec.partition("=")
        device = None if dev in ("", "default") else (int(dev) if dev.isdigit() else dev)
        specs.append((name or "Speaker", device))

    def listen(name: str, device) -> None:
        buf: list = []
        n_needed = int(chunk_seconds * rate)

        def cb(indata, frames, t, status):  # noqa: ARG001
            buf.append(indata[:, 0].copy())

        with sd.InputStream(samplerate=rate, channels=1, dtype="float32", device=device, callback=cb):
            while True:
                time.sleep(0.2)
                if sum(len(b) for b in buf) < n_needed:
                    continue
                audio = np.concatenate(buf)
                buf.clear()
                if float(np.sqrt(np.mean(audio ** 2))) < 0.004:  # silence
                    continue
                segs, _ = whisper.transcribe(audio, language=language, vad_filter=True)
                text = " ".join(s.text.strip() for s in segs).strip()
                if text:
                    out.put({"speaker": name, "text": text, "ts": time.time()})

    for name, device in specs:
        threading.Thread(target=listen, args=(name, device), daemon=True).start()
    while True:
        yield out.get()
