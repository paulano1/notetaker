import json
from pathlib import Path

from notetaker.agents import CommandAgent, HeuristicAgent, extract_json
from notetaker.board import Board
from notetaker.obsidian import ObsidianSink
from notetaker.session import Session, SessionConfig
from notetaker.sources import parse_line


def test_board_apply_dedupes_and_links():
    b = Board()
    b.apply([{"op": "add_node", "id": "a", "label": "Local first", "kind": "topic"},
             {"op": "add_node", "id": "b", "label": "Manim board", "parent": "a"}])
    s = b.apply([{"op": "add_node", "id": "a2", "label": "local first"},          # dup by label
                 {"op": "link", "src": "b", "dst": "Local first", "relation": "supports"},
                 {"op": "update_node", "id": "b", "kind": "decision"},
                 {"op": "link", "src": "a", "dst": "missing"},                     # ignored
                 {"op": "bogus"}])
    assert set(b.nodes) == {"a", "b"}
    assert b.nodes["b"].kind == "decision"
    assert len(b.edges) == 2
    assert [o["op"] for o in s.ops] == ["link", "update_node"]
    assert len(b.history) == 2 and len(b.history[0].nodes) == 2


def test_positions_are_stable_and_non_overlapping():
    b = Board()
    b.apply([{"op": "add_node", "id": "root", "label": "Root"}])
    for i in range(12):
        b.apply([{"op": "add_node", "id": f"n{i}", "label": f"Node {i}", "parent": "root" if i % 2 else None}])
    first = (b.history[1].nodes[1]["x"], b.history[1].nodes[1]["y"])
    assert (b.nodes["n0"].x, b.nodes["n0"].y) == first
    pts = [(n.x, n.y) for n in b.nodes.values()]
    for i, p in enumerate(pts):
        for q in pts[i + 1:]:
            assert abs(p[0] - q[0]) >= Board.NOTE_W * 0.99 or abs(p[1] - q[1]) >= Board.NOTE_H * 0.99


def test_save_load_roundtrip(tmp_path):
    b = Board()
    b.apply([{"op": "add_node", "id": "x", "label": "X"}], summary="hi")
    b.save(tmp_path / "board.json")
    b2 = Board.load(tmp_path / "board.json")
    assert b2.nodes["x"].label == "X" and b2.history[0].summary == "hi"


def test_extract_json_from_noisy_output():
    out = 'Sure! ```json\n{"summary": "s {x}", "ops": [{"op": "focus", "id": "a"}]}\n``` done'
    assert extract_json(out)["ops"][0]["id"] == "a"


def test_command_agent_with_fake_cli(tmp_path):
    fake = tmp_path / "fake_agent.py"
    fake.write_text('import sys, json; sys.stdin.read(); print("thinking...\\n" + json.dumps('
                    '{"summary": "ok", "notes": "- n", "ops": [{"op": "add_node", "id": "i", "label": "Idea"}]}))')
    agent = CommandAgent(f"python3 {fake}")
    res = agent.run("(empty)", [{"speaker": "A", "text": "hello"}])
    assert res.summary == "ok" and res.ops[0]["label"] == "Idea"


def test_parse_line():
    u = parse_line("Ana: hi there")
    assert (u["speaker"], u["text"]) == ("Ana", "hi there")
    assert parse_line("[00:01] Ben: yo")["speaker"] == "Ben"
    assert parse_line("# comment") is None
    assert parse_line('{"speaker": "C", "text": "j"}')["speaker"] == "C"


def test_session_end_to_end_with_obsidian_files(tmp_path):
    vault = tmp_path / "vault"
    sink = ObsidianSink(vault, "demo", mode="files")
    cfg = SessionConfig(name="demo", root=tmp_path / "sessions", batch_utterances=2, render=False)
    s = Session(cfg, HeuristicAgent(), sink)
    lines = [{"speaker": "Ana", "text": "We should build a local first whiteboard"},
             {"speaker": "Ben", "text": "What if it draws ideas live while we talk?"},
             {"speaker": "Ana", "text": "Let's go with Manim for the board"}]
    events = []
    s.listeners.append(events.append)
    s.run(iter(lines))
    assert len(s.board.history) == 2
    assert any(e["type"] == "step" for e in events)
    note = (vault / "Whiteboard/demo/demo.md").read_text()
    assert "## Step 0" in note and "[[" in note
    assert len(list((vault / "Whiteboard/demo/ideas").glob("*.md"))) == 3
    data = json.loads((tmp_path / "sessions/demo/board.json").read_text())
    assert len(data["history"]) == 2
