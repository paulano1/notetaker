"""Replay meetings through the real Session pipeline and save every board.

    python -m evals.run --split dev --agent claude --batch 20 --parallel 5 --out runs/baseline
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from notetaker.agents import make_agent
from notetaker.session import Session, SessionConfig

from . import dataset


class Timed:
    """Wraps an agent to record per-call latency and failures."""

    def __init__(self, agent):
        self.agent, self.name, self.calls = agent, getattr(agent, "name", "agent"), []

    def run(self, board, transcript, context=None, preread=None, final=False):
        t = time.time()
        try:
            res = self.agent.run(board, transcript, context, preread=preread, final=final)
            self.calls.append({"s": round(time.time() - t, 1), "ok": True})
            return res
        except Exception as e:
            self.calls.append({"s": round(time.time() - t, 1), "ok": False, "err": str(e)[:300]})
            raise


def replay(m: dataset.Meeting, out: Path, agent_name: str, batch: int, model: str | None, timeout: float) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    if (out / m.id / "result.json").exists():
        return json.loads((out / m.id / "result.json").read_text())
    agent = Timed(make_agent(agent_name, model=model or "llama3.1", timeout=timeout))
    s = Session(SessionConfig(name=m.id, root=out, batch_utterances=batch, batch_seconds=1e9, render=False,
                              fallback_to_heuristic=False), agent)
    for u in m.utterances:
        s.feed({**u, "ts": 0})
    s.stop()
    t = time.time()
    s.run(iter(()))  # source already drained into the queue
    res = {"meeting": m.id, "steps": len(s.board.history), "seconds": round(time.time() - t),
           "calls": agent.calls, "failed": sum(not c["ok"] for c in agent.calls),
           "board": s.board.current}
    (out / m.id / "result.json").write_text(json.dumps(res, indent=1))
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="dev")
    ap.add_argument("--meetings", nargs="*")
    ap.add_argument("--agent", default="claude")
    ap.add_argument("--model")
    ap.add_argument("--batch", type=int, default=20)
    ap.add_argument("--parallel", type=int, default=5)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    ids = a.meetings or dataset.SPLITS[a.split]
    meetings = [dataset.load(i) for i in ids]
    with ThreadPoolExecutor(a.parallel) as ex:
        for r in ex.map(lambda m: replay(m, a.out, a.agent, a.batch, a.model, a.timeout), meetings):
            lat = [c["s"] for c in r["calls"]]
            print(f"{r['meeting']}: {r['steps']} steps, {r['failed']} failed calls, "
                  f"median {sorted(lat)[len(lat)//2] if lat else 0}s/call, {r['seconds']}s total", file=sys.stderr)


if __name__ == "__main__":
    main()
