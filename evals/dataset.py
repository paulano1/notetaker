"""Public meeting data with human-written minutes, used as answer keys.

ELITR Minuting Corpus (Nedoluzhko et al., LREC 2022), CC BY-NC-SA 4.0:
http://hdl.handle.net/11234/1-4692. Downloaded on demand into a cache folder and never
committed, because the licence does not allow redistribution for commercial use.
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CACHE = Path(os.environ.get("NOTETAKER_EVAL_CACHE", Path.home() / ".cache" / "notetaker-evals"))
ELITR_URL = ("https://lindat.mff.cuni.cz/repository/server/api/core/bitstreams/"
             "76466f35-1bac-47bf-958b-c235b1fb4966/content")
NAMES = ["Ana", "Ben", "Chen", "Dara", "Eli", "Femi", "Gus", "Hana", "Ivo", "Jun", "Kai", "Lena", "Mo", "Nia",
         "Omar", "Pia", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Vik", "Wren", "Yara", "Zoe"]

# meetings with 2+ independent minutes and a manageable length
SPLITS = {
    "dev": ["meeting_en_dev_002", "meeting_en_dev_003", "meeting_en_dev_005", "meeting_en_dev_006",
            "meeting_en_dev_008"],
    "test": ["meeting_en_test_002", "meeting_en_test_003", "meeting_en_test_004", "meeting_en_test_007",
             "meeting_en_test_010", "meeting_en_test_016"],
}


@dataclass
class Meeting:
    id: str
    utterances: list[dict]
    minutes: list[str] = field(default_factory=list)


def fetch() -> Path:
    root = CACHE / "elitr"
    if not (root / "elitr-minuting-corpus-en").exists():
        root.mkdir(parents=True, exist_ok=True)
        print(f"downloading ELITR Minuting Corpus (CC BY-NC-SA 4.0) into {root} …")
        with urllib.request.urlopen(ELITR_URL, timeout=120) as r:
            zipfile.ZipFile(io.BytesIO(r.read())).extractall(root)
    return root / "elitr-minuting-corpus-en"


def _readable(text: str) -> str:
    text = re.sub(r"\[PERSON(\d+)\]", lambda m: NAMES[(int(m.group(1)) - 1) % len(NAMES)], text)
    text = re.sub(r"\[ORGANIZATION(\d+)\]", lambda m: "Org " + chr(64 + int(m.group(1))), text)
    text = re.sub(r"\[PROJECT(\d+)\]", lambda m: "Project " + chr(64 + int(m.group(1))), text)
    text = re.sub(r"\[(ANNOTATOR\d+|URL|EMAIL|PASSWORD|PHONE|NUMBER\d*|LOCATION\d*|OTHER\d*)\]", lambda m: m.group(1).title(), text)
    text = re.sub(r"<[^>]+/?>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def load(meeting_id: str) -> Meeting:
    split = meeting_id.split("_")[2]
    d = fetch() / split / meeting_id
    tfile = sorted(d.glob("transcript_*.txt"))[0]
    utts, speaker = [], None
    for raw in tfile.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^\(PERSON(\d+)\)\s*(.*)$", raw.strip())
        if m:
            speaker, raw = NAMES[(int(m.group(1)) - 1) % len(NAMES)], m.group(2)
        text = _readable(raw)
        if text and len(text.split()) >= 2:
            utts.append({"speaker": speaker, "text": text})
    minutes = [_readable_block(p.read_text(encoding="utf-8", errors="replace")) for p in sorted(d.glob("minutes_*.txt"))]
    return Meeting(meeting_id, utts, [m for m in minutes if len(m) > 80])


def _readable_block(text: str) -> str:
    return "\n".join(_readable(ln) if ln.strip() else "" for ln in text.splitlines()).strip()


def split(name: str) -> list[Meeting]:
    return [load(m) for m in SPLITS[name]]


if __name__ == "__main__":
    for s in SPLITS:
        for m in split(s):
            print(s, m.id, len(m.utterances), "utterances,", len(m.minutes), "minutes")
    print(json.dumps(load("meeting_en_dev_005").utterances[:4], indent=1))
