# Installing notetaker (written for a coding agent)

This file is meant to be handed to a local coding agent (Claude Code, Codex, …):

> Install notetaker on this Mac by following INSTALL.md in this repo.

Agents: follow the steps in order, run the checks, and report what passed. Ask the user before anything
marked **ask**. Don't use `sudo`.

## 0. Preconditions

```bash
uname -s                      # must be Darwin
command -v brew || ls /opt/homebrew/bin/brew /usr/local/bin/brew
command -v git
```

If Homebrew is missing, **ask** the user to install it from https://brew.sh. It needs their password, so
don't run it yourself. Then continue.

## 1. Get the code

Skip this step if you are already inside the repo. Otherwise:

```bash
git clone https://github.com/paulano1/notetaker.git ~/notetaker && cd ~/notetaker
```

## 2. Pick settings

The installer works these out by itself, but confirm them with the user:

- **Agent**: run `command -v claude codex gemini ollama`. The first one found is used. **Ask** if more than
  one is installed. Mention that `claude`/`codex`/`gemini` send the transcript to their provider's API, and
  that `ollama` keeps everything on the machine.
- **Obsidian vault**: the installer picks the most recently opened vault from
  `~/Library/Application Support/obsidian/obsidian.json`. **Ask** if the user keeps several vaults.
- **Start at login**: **ask**. If yes, add `--login`.

## 3. Run the installer

```bash
./install.sh --agent <agent> --vault "<vault path>" [--login]
```

The installer is idempotent. It installs Homebrew packages (python@3.12, ffmpeg, cairo, pango, pkg-config),
creates `~/.notetaker/venv`, installs this repo in editable mode with the Manim, audio and menu-bar extras,
writes `~/.notetaker/config.json`, creates `~/Applications/Notetaker.app`, and launches it.

## 4. Verify

```bash
~/.local/bin/notetaker agents                       # chosen agent ✓, manim ✓, ffmpeg ✓
pgrep -fl "notetaker menubar"                        # menu-bar app is running
cat ~/.notetaker/config.json
cd "$(mktemp -d)" && ~/.local/bin/notetaker --sessions . run ~/notetaker/examples/brainstorm.txt \
    --agent heuristic --name smoke --no-server --no-render && ls smoke   # board.json, transcript.jsonl
```

Then end-to-end with the real agent. This takes about a minute, and the Manim clips render in the background:

```bash
~/.local/bin/notetaker run ~/notetaker/examples/brainstorm.txt --name install-check --batch 5 --open --stay
```

The browser should show a titled board with zones, a flow diagram, an options table and next steps. In the
vault, `Whiteboard/install-check/` should contain the meeting log and `install-check – board.md`.

## 5. Tell the user

- Look for **✎** in the menu bar. **Start listening** asks for a session name, then records from the
  microphones in `config.json` → `mics`. macOS asks for microphone permission the first time.
- For two people, set one entry per person: `"mics": ["Ana=1", "Ben=3"]`. List device numbers with
  `notetaker mics`. If it says no microphone was found, connect one first; the menu bar offers a typed
  session instead.
- **Recent boards** reopens any past session with its full timeline.
- Logs are in `~/.notetaker/logs/`.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `pangocairo` / `cairo` errors while installing manim | `brew install cairo pango pkg-config`, then re-run `./install.sh` |
| Menu bar shows ✎ but sessions say "agent not found" | the app's PATH is in `config.json` → `path`; add the folder that holds the agent (`dirname $(command -v claude)`), or re-run `./install.sh` from a terminal where the agent works |
| No ✎ in the menu bar | `open ~/Applications/Notetaker.app`, then check `~/.notetaker/logs/menubar.log` |
| "No microphone found" | `notetaker mics` lists no inputs: plug in a mic/headset (a Mac Studio or Mac mini has none built in) |
| Microphone gives nothing | System Settings → Privacy & Security → Microphone: allow Notetaker (or Terminal) |
| Notes don't appear in Obsidian | check `vault` in `config.json` points at the vault folder (the one that contains `.obsidian/`) |
| Uninstall | `./install.sh --uninstall` (keeps `~/.notetaker/sessions` and the config) |
