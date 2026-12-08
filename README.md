# notetaker — a local-first running whiteboard

Two people talk through ideas. notetaker listens, and as the conversation goes it:

1. **turns speech into a transcript**: local Whisper, stdin, a file, or the viewer's text box
2. **asks an agent you already have installed** (Claude Code, Codex, Gemini CLI, Ollama, or any CLI) to pull out
   ideas, questions, decisions, actions and risks, and how they connect
3. **takes notes in Obsidian** through the `obsidian` CLI, or by writing Markdown into the vault: a running meeting
   note plus one wikilinked note per idea, so Obsidian's graph view mirrors the board
4. **draws the board with Manim**: every step of the conversation becomes a short animated clip and a still frame
5. **lets you navigate the history** in a local viewer: scrub the timeline, step with ←/→, replay the whole
   discussion, or click any sticky note to jump to the moment it was first said

Everything runs on your machine. The only network traffic is whatever your chosen agent CLI makes itself. Ollama
keeps that fully offline too.

```
 mic / stdin / file / browser
            │ utterances
            ▼
   ┌──── scribe ─────┐  batches of utterances + current board outline
   │  local agent CLI │ ───────────────────────────────▶ JSON ops
   └────────┬────────┘   (add_node, link, update_node, focus)
            ▼
     Board (validated ops → append-only history of steps)
       │             │                   │
       ▼             ▼                   ▼
   Obsidian      Manim renderer     viewer (SSE, 127.0.0.1)
   notes         clips/ + frames/   timeline · replay · jump-to-idea
```

## Install

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[manim]'          # Manim board (needs ffmpeg, cairo, pango)
pip install -e '.[audio]'          # optional: live microphone transcription (faster-whisper)
notetaker agents                   # shows which agent CLIs / obsidian / manim were found
```

Without Manim the viewer still works and uses its built-in live sketch of the same board.

## Use

Live, with two microphones (one per person, so each utterance is labelled by speaker), Claude Code as the scribe
and notes going into your vault:

```bash
notetaker run mic --mic Ana=1 --mic Ben=3 --agent claude --vault ~/Obsidian/Main --open
```

Run `python -m sounddevice` to list device numbers. One mic is fine too (`--mic Room=default`). Every utterance
is then labelled with that one name.

Other inputs:

```bash
notetaker run examples/brainstorm.txt --pace 2 --agent claude --open        # replay a transcript
your-speech-to-text | notetaker run stdin --agent ollama --model llama3.1   # pipe "Name: text" lines
notetaker run browser --agent codex --open                                  # type into the viewer
```

Browse or re-render a past session:

```bash
notetaker view demo --open
notetaker render demo --quality medium_quality --force
```

### Agents

| `--agent`   | command it runs                               |
|-------------|-----------------------------------------------|
| `claude`    | `claude -p --output-format text` (prompt on stdin) |
| `codex`     | `codex exec --skip-git-repo-check -`          |
| `gemini`    | `gemini -p {prompt}`                          |
| `ollama`    | `ollama run {model}`                          |
| `auto`      | first of the above found on PATH, else `heuristic` |
| `heuristic` | built-in keyword rules: no model, for demos/tests |

Use anything else with `--agent-cmd "my-agent --flag"`. The prompt goes to stdin, or to the argument written
as `{prompt}`. The agent only has to print one JSON object (see `notetaker/agents.py` for the prompt and schema).
Its output is validated before it touches the board, and if a call fails, that batch falls back to the heuristic
scribe so the session keeps going.

### Obsidian

`--obsidian auto` (the default) uses the official `obsidian` CLI (Obsidian 1.12+, app running) when it's on
PATH. Otherwise it writes files straight into `--vault`. Obsidian picks up those files live either way. The CLI
command templates are in `notetaker/obsidian.py` (`DEFAULT_TEMPLATES`) in case your CLI version uses different
flags. If a CLI call fails and `--vault` is set, the note is written as a file instead.

```
<vault>/Whiteboard/<session>/<session>.md      meeting note: per-step summary, notes, collapsible transcript
<vault>/Whiteboard/<session>/ideas/<Idea>.md   one note per idea, frontmatter (kind, speaker, step), wikilinks
```

## Session folder

```
sessions/<name>/board.json        full history: every step's ops, transcript and board snapshot
sessions/<name>/transcript.jsonl  raw utterances
sessions/<name>/clips/step_N.mp4  Manim transition into step N
sessions/<name>/frames/step_N.png board after step N
```

Running `notetaker run --name <existing>` resumes a session.

## Tuning

* `--batch 4 --batch-seconds 20`: how much conversation goes into one agent call and one history step.
  If the agent falls behind, waiting utterances are processed in further batches, so nothing is dropped.
* `--quality low_quality|medium_quality|high_quality`: Manim render quality (low ≈ 2 s per step).
* Board layout is incremental: a sticky never moves once placed, the way it works on a real whiteboard. Children
  orbit their parent, and new topics spiral outward.

## Develop

```bash
pip install -e '.[dev,manim]' && pytest
```
