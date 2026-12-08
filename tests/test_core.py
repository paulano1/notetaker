import json

from notetaker.agents import CommandAgent, HeuristicAgent, extract_json, parse_result
from notetaker.board import Board, normalize
from notetaker.layout import layout_board
from notetaker.obsidian import ObsidianSink, board_markdown
from notetaker.session import Session, SessionConfig
from notetaker.sources import parse_line

BOARD = {
    "title": "Plan", "subtitle": "A & B",
    "sections": [
        {"id": "goal", "title": "Goal", "kind": "text", "items": [{"text": "Ship a live whiteboard"}]},
        {"id": "qs", "title": "Open questions", "kind": "list",
         "items": [{"id": "renderer", "text": "Which renderer?", "type": "question",
                    "children": [{"text": "Manim"}, {"text": "SVG"}]}]},
        {"id": "flow", "title": "How it works", "kind": "flow",
         "items": [{"id": "mic", "text": "Mic"}, {"id": "stt", "text": "Whisper"}, {"id": "agent", "text": "Agent"},
                   {"id": "md", "text": "Obsidian"}],
         "links": [["mic", "stt"], ["stt", "agent", "batched"], ["agent", "md"], ["agent", "nope"]]},
        {"id": "opts", "title": "Options", "kind": "table", "columns": ["Option", "Pros", "Cons"],
         "rows": [{"cells": ["Manim", "pretty", "slow"]}, ["SVG", "fast"]]},
        {"id": "next", "title": "Next steps", "kind": "checklist", "items": [{"text": "Write README", "owner": "Ana"}]},
        {"title": "", "items": []},  # dropped: no title
        "garbage",
    ],
}


def test_normalize_clamps_and_validates():
    b = normalize(BOARD)
    assert [s["id"] for s in b["sections"]] == ["goal", "qs", "flow", "opts", "next"]
    flow = b["sections"][2]
    assert flow["links"] == [["mic", "stt", ""], ["stt", "agent", "batched"], ["agent", "md", ""]]
    opts = b["sections"][3]
    assert opts["rows"][1]["cells"] == ["SVG", "fast", ""]
    assert b["sections"][1]["items"][0]["children"][0]["id"] == "manim"


def test_ids_survive_rewording_free_agent_output():
    b1 = normalize(BOARD)
    raw = json.loads(json.dumps(BOARD))
    raw["sections"][4]["items"][0] = {"text": "Write README", "owner": "Ana", "status": "done"}  # no id
    b2 = normalize(raw, b1)
    assert b2["sections"][4]["items"][0]["id"] == b1["sections"][4]["items"][0]["id"]


def test_commit_diff_and_changes():
    board = Board()
    board.commit(BOARD, summary="start")
    raw = json.loads(json.dumps(board.current))
    raw["sections"][1]["items"][0].update(status="answered", note="Both")
    raw["sections"][3]["rows"][0]["status"] = "decided"
    raw["sections"].append({"title": "Risks", "kind": "list", "items": [{"text": "Latency", "type": "risk"}]})
    s = board.commit(raw)
    assert "item:qs:renderer" in s.diff["status"]
    assert "section:risks" in s.diff["added"]
    assert any(c.startswith("answered") for c in s.changes)
    assert s.layout["prims"] and s.layout["w"] > 10


def test_layout_has_no_overlapping_zones():
    lay = layout_board(normalize(BOARD))
    zones = [p for p in lay["prims"] if p["t"] == "rect" and p["g"].startswith("section:") and p["w"] > 1]
    assert len(zones) == 5
    for i, a in enumerate(zones):
        for b in zones[i + 1:]:
            overlap = a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]
            assert not overlap, (a["g"], b["g"])
    assert all(p["y"] + 0.01 < lay["h"] for p in lay["prims"] if p["t"] == "text")


def test_save_load_roundtrip(tmp_path):
    b = Board()
    b.commit(BOARD, summary="hi")
    b.save(tmp_path / "board.json")
    b2 = Board.load(tmp_path / "board.json")
    assert b2.current == b.current and b2.history[0].summary == "hi"


def test_extract_json_from_noisy_output():
    out = 'Sure! ```json\n{"summary": "s {x}", "board": {"title": "T", "sections": []}}\n``` done {"x": 1}'
    assert extract_json(out)["board"]["title"] == "T"
    assert parse_result(out).summary == "s {x}"


def test_command_agent_with_fake_cli(tmp_path):
    fake = tmp_path / "fake_agent.py"
    fake.write_text('import sys, json; sys.stdin.read(); print("thinking...\\n" + json.dumps('
                    '{"summary": "ok", "notes": "- n", "board": {"title": "T", "sections": []}}))')
    res = CommandAgent(f"python3 {fake}").run({"title": "", "sections": []}, [{"speaker": "A", "text": "hello"}])
    assert res.summary == "ok" and res.board["title"] == "T"


def test_parse_line():
    u = parse_line("Ana: hi there")
    assert (u["speaker"], u["text"]) == ("Ana", "hi there")
    assert parse_line("[00:01] Ben: yo")["speaker"] == "Ben"
    assert parse_line("# comment") is None
    assert parse_line('{"speaker": "C", "text": "j"}')["speaker"] == "C"


def test_board_markdown_has_tasks_tables_and_mermaid():
    md = board_markdown(normalize(BOARD), "s", 0)
    assert "- [ ] Write README — Ana" in md and "```mermaid" in md and "| Option | Pros | Cons |" in md


def test_session_end_to_end_with_obsidian_files(tmp_path):
    vault = tmp_path / "vault"
    cfg = SessionConfig(name="demo", root=tmp_path / "sessions", batch_utterances=2, render=False)
    s = Session(cfg, HeuristicAgent(), ObsidianSink(vault, "demo", mode="files"))
    lines = [{"speaker": "Ana", "text": "We should build a local first whiteboard"},
             {"speaker": "Ben", "text": "How do we tell speakers apart?"},
             {"speaker": "Ana", "text": "Let's go with one mic per person"},
             {"speaker": "Ben", "text": "I'll build the menu bar app"}]
    events = []
    s.listeners.append(events.append)
    s.run(iter(lines))
    assert len(s.board.history) == 2
    assert any(e["type"] == "step" for e in events)
    zones = {sec["id"]: sec for sec in s.board.current["sections"]}
    assert zones["questions"]["items"][0]["status"] == "answered"
    assert zones["next"]["items"][0]["owner"] == "Ben"
    assert "## " in (vault / "Whiteboard/demo/demo.md").read_text()
    assert "- [ ] " in (vault / "Whiteboard/demo/demo – board.md").read_text()


def test_source_failure_is_reported_and_session_keeps_taking_typed_input(tmp_path):
    import threading

    def broken():
        yield {"speaker": "Ana", "text": "we should ship the onboarding checklist this week", "ts": 0}
        raise RuntimeError("mic unplugged")

    s = Session(SessionConfig(name="x", root=tmp_path, render=False, batch_utterances=1, keep_on_source_error=True),
                HeuristicAgent())
    t = threading.Thread(target=s.run, args=(broken(),), daemon=True)
    t.start()
    for _ in range(100):
        if s.status.get("source_error"):
            break
        t.join(0.05)
    assert "mic unplugged" in s.status["source_error"]
    assert t.is_alive()  # still running: the viewer's text box can feed it
    s.feed({"speaker": "Ben", "text": "I'll write the checklist draft by Friday", "ts": 0})
    s.stop()
    t.join(5)
    assert not t.is_alive()
    assert len(s.board.history) == 2


def test_resolve_mics_errors_clearly(monkeypatch):
    import pytest
    from notetaker import sources

    monkeypatch.setattr(sources, "input_devices", lambda: [])
    with pytest.raises(SystemExit, match="No microphone found"):
        sources.resolve_mics(["Me=default"])
    devs = [{"index": 2, "name": "MacBook Pro Microphone", "channels": 1, "default": True},
            {"index": 5, "name": "USB Audio", "channels": 1, "default": False}]
    monkeypatch.setattr(sources, "input_devices", lambda: devs)
    assert sources.resolve_mics(["Ana=default", "Ben=usb", "Cy=2"]) == [("Ana", 2), ("Ben", 5), ("Cy", 2)]
    with pytest.raises(SystemExit, match="not found"):
        sources.resolve_mics(["Ana=9"])


def test_wrap_up_rereads_the_whole_meeting(tmp_path):
    from notetaker.agents import AgentResult, build_prompt

    class Facilitator:
        name = "fake"

        def __init__(self):
            self.calls = []

        def run(self, board, transcript, context=None, preread=None, final=False):
            self.calls.append((final, len(transcript)))
            b = json.loads(json.dumps(board)) or {"title": "Plan", "sections": []}
            if final:
                b["sections"] = [{"id": "decisions", "title": "Decisions", "kind": "list",
                                  "items": [{"id": "d1", "text": "Ship on Friday", "status": "decided"}]}]
            return AgentResult(board=b, summary="tidy" if final else "step")

    f = Facilitator()
    s = Session(SessionConfig(name="w", root=tmp_path, batch_utterances=2, render=False), f)
    s.run(iter([{"speaker": "A", "text": f"line {i}"} for i in range(5)]))
    assert f.calls[-1] == (True, 5)  # one final pass over all five lines
    assert s.board.history[-1].summary == "tidy"
    assert s.board.current["sections"][0]["items"][0]["text"] == "Ship on Friday"
    p = build_prompt({}, [{"speaker": "A", "text": "hi"}], None, None, final=True)
    assert "THE MEETING HAS ENDED" in p and "FULL MEETING TRANSCRIPT" in p and "EARLIER CONVERSATION" not in p
