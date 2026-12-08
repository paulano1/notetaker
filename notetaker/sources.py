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


class SourceError(RuntimeError):
    """A transcript source failed while running (e.g. the microphone was unplugged)."""


def input_devices() -> list[dict]:
    """Audio input devices visible right now: [{"index", "name", "channels", "default"}]."""
    import sounddevice as sd

    try:
        default_in = sd.default.device[0]
    except Exception:  # noqa: BLE001
        default_in = -1
    return [{"index": i, "name": d["name"], "channels": d["max_input_channels"], "default": i == default_in}
            for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


def resolve_mics(mics: list[str]) -> list[tuple[str, int]]:
    """Turn NAME=DEVICE specs into (name, device index), failing early with a readable message.

    DEVICE may be "default", a device number, or part of a device name ("airpods", "usb").
    """
    try:
        devices = input_devices()
    except ImportError as e:  # pragma: no cover - optional deps
        raise SystemExit(f"mic source needs the audio extra: pip install 'notetaker[audio]' ({e})")
    if not devices:
        raise SystemExit("No microphone found: this Mac has no audio input device right now. Connect a mic or "
                         "headset (or pair AirPods/iPhone), then try again, or type into the board instead "
                         "(`notetaker run browser`).")
    listing = "; ".join(f"{d['index']} = {d['name']}" for d in devices)
    out = []
    for spec in mics or ["Speaker=default"]:
        name, _, dev = spec.partition("=")
        dev = dev.strip()
        if dev in ("", "default"):
            match = next((d for d in devices if d["default"]), devices[0])
        elif dev.isdigit():
            match = next((d for d in devices if d["index"] == int(dev)), None)
        else:
            match = next((d for d in devices if dev.lower() in d["name"].lower()), None)
        if match is None:
            raise SystemExit(f"microphone {dev!r} (for {name or 'Speaker'}) not found. Input devices: {listing}")
        out.append((name.strip() or "Speaker", match["index"]))
    return out


def mic_source(mics: list[str], model: str = "base.en", chunk_seconds: float = 6.0, language: str | None = "en",
               on_status=None) -> Iterator[dict]:
    """Validate the microphones now (so a bad setup fails before the session starts), then stream utterances.

    Audio is cut at natural pauses: an utterance ends after ~0.7 s of quiet once at least 1.5 s were heard,
    or after `chunk_seconds * 2.5` seconds of continuous speech, so sentences are not chopped mid-word.
    """
    specs = resolve_mics(mics)
    return _mic_stream(specs, model, chunk_seconds, language, on_status or (lambda _s: None))


def _mic_stream(specs, model, chunk_seconds, language, on_status) -> Iterator[dict]:
    import numpy as np
    import sounddevice as sd
    from faster_whisper import WhisperModel

    rate, block = 16000, 0.1
    on_status(f"loading speech model ({model})…")
    whisper = WhisperModel(model, device="auto", compute_type="int8")
    out: queue.Queue = queue.Queue()
    lock = threading.Lock()  # one transcription at a time keeps CPU use sane with several mics
    max_s, min_s, quiet_s = max(4.0, chunk_seconds * 2.5), 1.5, 0.7

    def listen(name: str, device) -> None:
        try:
            blocks: queue.Queue = queue.Queue()

            def cb(indata, frames, t, status):  # noqa: ARG001
                blocks.put(indata[:, 0].copy())

            with sd.InputStream(samplerate=rate, channels=1, dtype="float32", device=device, callback=cb,
                                blocksize=int(rate * block)):
                heard: list = []
                voiced, quiet = 0.0, 0.0
                floor = 0.003  # background noise level: follows quiet moments down at once, creeps up slowly
                last_audio = time.time()
                while True:
                    try:
                        b = blocks.get(timeout=3)
                    except queue.Empty:
                        if time.time() - last_audio > 3:
                            raise SourceError(f"microphone for {name} stopped sending audio (unplugged?)")
                        continue
                    last_audio = time.time()
                    rms = float(np.sqrt(np.mean(b ** 2)))
                    floor = rms if rms < floor else min(floor * 1.002, 0.05)
                    loud = rms > max(0.006, floor * 3)
                    if loud:
                        heard.append(b)
                        voiced += block
                        quiet = 0.0
                    elif heard:
                        heard.append(b)
                        quiet += block
                    dur = len(heard) * block
                    if not heard or not ((voiced >= min_s and quiet >= quiet_s) or dur >= max_s
                                         or (voiced < min_s and quiet >= quiet_s * 2)):
                        continue
                    audio = np.concatenate(heard)
                    enough = voiced >= 0.4
                    heard, voiced, quiet = [], 0.0, 0.0
                    if not enough:
                        continue
                    with lock:
                        segs, _ = whisper.transcribe(audio, language=language, vad_filter=True)
                        text = " ".join(s.text.strip() for s in segs).strip()
                    if text:
                        out.put({"speaker": name, "text": text, "ts": time.time()})
        except Exception as e:  # noqa: BLE001
            out.put(SourceError(f"{name}: {e}") if not isinstance(e, SourceError) else e)

    for name, device in specs:
        threading.Thread(target=listen, args=(name, device), daemon=True).start()
    on_status("listening · " + ", ".join(n for n, _ in specs))
    while True:
        item = out.get()
        if isinstance(item, Exception):
            raise item
        yield item
