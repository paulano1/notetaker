<p align="center"><img src="assets/logo.svg" width="112" alt="Notetaker logo"></p>

# notetaker — a local-first running whiteboard

Two people talk through ideas. notetaker keeps the whiteboard the way a very organised facilitator would,
and it runs on your machine:

1. **Transcript**: local Whisper (one mic per person labels the speakers), stdin, a file, or the viewer's text box.
2. **Facilitator**: an agent you already have installed (Claude Code, Codex, Gemini CLI, Ollama, or any CLI)
   revises the **whole board** every few lines. It gives the board a title and labelled zones (goal, open
   questions, decisions, next steps with owners, risks…) and picks the right shape for each one: bullets, a
   checklist, a **flow diagram** when someone explains a process, or a **table** when options are compared. It
   edits as it goes: it tightens wording, merges duplicates, marks questions as answered, crosses out dropped
   ideas and ticks off finished actions.
3. **Obsidian**: a live board note (tasks, tables, Mermaid flowcharts) plus an append-only meeting log with what
   changed at each step and the transcript.
4. **Manim**: each revision becomes a short clip of the board being edited: zones grow, items are written in,
   rejected ideas get struck through.
5. **History**: a local viewer with a timeline. Step with ←/→, replay the whole discussion, or click any item to
   jump to the moment it first appeared.
6. **macOS menu bar**: start and stop sessions and reopen past boards from the Notetaker icon in the top bar.
   Recent macOS versions may not give a menu-bar place to an app that isn't signed with a developer
   certificate; Notetaker then shows a Dock icon with the same menu (right-click it). If Notetaker is listed
   in System Settings → Menu Bar → Allow in the Menu Bar, turning it on brings the icon back.

```
 mic / stdin / file / browser
            │ utterances
            ▼
   ┌──── facilitator ─────┐  current board + new lines  ─▶  revised board (JSON)
   │  local agent CLI      │
   └──────────┬───────────┘
              ▼
   normalise → diff → layout (one display list) → history step
       │                    │                  │
       ▼                    ▼                  ▼
   Obsidian notes     Manim clip + frame    viewer (SVG, SSE, 127.0.0.1)
```

## Install on a Mac

```bash
git clone https://github.com/paulano1/notetaker.git && cd notetaker
./install.sh --login          # Homebrew deps, venv, config, ~/Applications/Notetaker.app, starts at login
```

Or ask your coding agent to *"install notetaker by following INSTALL.md"*. That file walks an agent through
the install, checks and troubleshooting. Settings live in `~/.notetaker/config.json` (agent, vault, mics…).
The menu-bar **Settings…** item opens that file.

## Install manually (any OS)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[manim]'          # Manim board (needs ffmpeg, cairo, pango)
pip install -e '.[audio]'          # optional: live microphone transcription (faster-whisper)
notetaker agents                   # shows which agent CLIs / obsidian / manim were found
```

Without Manim the viewer still works and draws the same board itself ("Live board").

## Use

Live, with two microphones (one per person, so each utterance is labelled by speaker), Claude Code as the scribe
and notes going into your vault:

```bash
notetaker run mic --mic Ana=1 --mic Ben=3 --agent claude --vault ~/Obsidian/Main --open
```

Run `notetaker mics` to list device numbers (a device can also be named by part of its name, e.g. `--mic Ana=usb`). One mic is fine too (`--mic Room=default`). Every utterance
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
PATH. Otherwise it writes files straight into `--vault`, and Obsidian picks up those files live. The CLI command
templates are in `notetaker/obsidian.py` (`DEFAULT_TEMPLATES`) in case your CLI version uses different flags.

```
<vault>/Whiteboard/<session>/<session>.md          meeting log: per step, what changed, notes, transcript
<vault>/Whiteboard/<session>/<session> – board.md  the current board: tasks, tables, Mermaid flowcharts
```

### Privacy

Transcription, the board, rendering and notes all stay on your machine. The agent is the one exception:
`claude`, `codex` and `gemini` send the batch of transcript and the current board to their provider. Use
`--agent ollama` (or any local model CLI) to keep everything offline.

## Phone remote (your phone as the mic and the screen)

Run the board from your phone while your Mac does the work: speech-to-text (Whisper), the facilitator
(Claude Code on your own subscription, or any other harness), Obsidian notes and Manim clips. The Mac serves the
phone app itself, so nothing is hosted publicly: audio and boards stay on your private network.

**On a tailnet** (Tailscale, with MagicDNS and HTTPS certificates enabled in the admin console):

```bash
notetaker remote setup tailscale --only-me   # publishes the hub with `tailscale serve`; only your login may use it
notetaker remote                             # run the hub (or ✎ → Phone remote → Start phone hub)
notetaker remote pair                        # one-time link + QR code: open it on the phone, tap Register
```

Then on the phone: Share → **Add to Home Screen**. Start a session, tap 🎙, talk. Each phone labels what it hears
with its own name, so two people with two phones get speaker labels for free.

**On any other network** (WireGuard, Headscale, a company VPN, a LAN): put the hub behind your TLS proxy, or let it
serve HTTPS itself. Phones only allow the microphone on `https://` pages.

```bash
notetaker remote setup custom --url https://notes.corp.example --identity-header X-Forwarded-User --allow-identity ana
notetaker remote setup custom --url https://192.168.1.20:8770 --bind 0.0.0.0 --allow 192.168.1.0/24 \
    --tls-cert ~/certs/mac.pem --tls-key ~/certs/mac-key.pem
```

**Devices**: `notetaker remote devices` lists them, `notetaker remote revoke <id|name>` removes one (or ✎ → Phone
remote → Registered devices). Pairing codes are single-use and expire in 10 minutes. Device secrets are stored
hashed in `~/.notetaker/remote/`. Every request must come from an allowed network, carry the proxy's identity
header when one is configured, come from the hub's own origin and carry a registered device token. Repeated
failures lock the client out for 15 minutes.

**Harnesses**: the phone picks the facilitator per session. Besides the built-in presets (`claude`, `codex`,
`gemini`, `ollama`), add any command that reads the prompt and prints the board JSON to `~/.notetaker/config.json`:

```json
"agents": { "devin": { "cmd": "devin -p {prompt}" }, "mine": { "cmd": "my-agent --json", "stdin": true } }
```

## Pre-reads and your agent (MCP)

Seed a session with its pre-read documents (an agenda, a brief, a spec). The facilitator reads them as
background: it uses their names and recognises agenda items, but only what is actually discussed goes on the
board. Add them from the phone (⋯ → Add pre-read), or from your coding agent over MCP:

```sh
notetaker mcp install        # registers the agent as a hub device and adds it to Claude Code
```

Then ask your agent, for example: *“start a notetaker session called Q3 pricing with ~/docs/agenda.md as
pre-read”*, *“what has been decided so far?”*, *“stop the session”*. Tools: `status`, `list_sessions`,
`start_session` (with pre-read files or text), `add_preread`, `say`, `get_board` (Markdown or JSON),
`get_transcript`, `stop_session`.

The MCP server is a client of your hub with its own device token (`~/.notetaker/mcp.json`, owner-only), so it
passes the same network and identity checks as a phone and shows up in `notetaker remote devices`, where
you can revoke it. For an agent on another machine: `notetaker remote pair` on the hub, then
`notetaker mcp link --pairing-link "<link>"` on the agent's machine. Other MCP clients: `notetaker mcp install`
prints the JSON to paste.

## Self-host anywhere

- **Mac**: `./install.sh` (menu-bar app) and `notetaker service install` to keep the hub running at login.
- **Linux box / NAS / home server**: `./install-host.sh --data /srv/notes`, then `notetaker service install`
  (systemd user service).
- **Docker**: `cp docker/.env.example .env`, set `TS_AUTHKEY`, then `docker compose up -d`. The hub joins
  your tailnet through a Tailscale sidecar and is not exposed anywhere else; `--profile lan` serves it on
  your LAN instead. Log in to Claude Code once inside: `docker compose exec hub claude`.
- **Durable storage**: point `sessions` in config at any disk or NAS mount, and/or mirror to any
  S3-compatible bucket (`"storage": {"s3": {"bucket": "..."}}`; credentials come only from the standard AWS
  environment or profile, never from the config file). `notetaker storage push|restore`.

## Session folder

```
~/.notetaker/sessions/<name>/board.json        full history: every revision, its diff, transcript and layout
~/.notetaker/sessions/<name>/transcript.jsonl  raw utterances
~/.notetaker/sessions/<name>/clips/step_N.mp4  Manim transition into step N
~/.notetaker/sessions/<name>/frames/step_N.png board after step N
```

Running `notetaker run --name <existing>` resumes a session.

## Tuning

* `--batch 4 --batch-seconds 20`: how much conversation goes into one agent call and one history step.
  If the agent falls behind, waiting utterances are processed in further batches, so nothing is dropped.
* `--quality low_quality|medium_quality|high_quality`: Manim render quality (low ≈ 2 s per step).
* Layout: zones flow into a three-column grid in the order the facilitator lists them. Flows and tables take two
  or three columns. Each flow diagram is laid out left to right by dependency.

## Develop

```bash
pip install -e '.[dev,manim]' && pytest
```
