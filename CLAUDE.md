# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

ttyx manages local and remote terminal sessions on macOS. It creates an isolated environment at `~/.ttyx` (`CC_HOME`) with custom Bash, tmux, Vim configs and remote web-terminal access (ttyd/tmate). The installer registers Tab completion in Bash and Zsh startup files unless --no-completion is set.

## Build & Validation

There is no compiled build step. Use these checks:

```bash
# Install into ~/.ttyx (macOS only)
./install.sh

# Shell syntax validation
bash -n install.sh bin/_cc-term-core bin/ttyx

# Python syntax validation
python3 -m py_compile bin/*.py

# Smoke tests
python3 bin/cc-state-manager.py show           # state manager

# CLI help
./bin/ttyx -h
```

Run `python3 -m unittest discover -s tests`. Verify changes with the syntax checks above plus manual smoke testing of the affected command.

## Architecture

### Isolation Model

- **`CC_HOME = ~/.ttyx`** — all runtime state, binaries, configs, and plugins live here
- **tmux socket `cc-term`** — all tmux commands use `-L cc-term` so sessions are fully isolated from any system tmux
- **`config/bash_profile`** — loaded via `exec bash --rcfile` in new iTerm2 tabs; defines PATH, aliases, and completions

### CLI Entry Points

`bin/cc-term` is a thin Bash wrapper that dispatches to:
- `bin/_cc-term-core` — the core CLI (~1000 lines Bash) handling sessions, remote access, state save/recover and updates

### Remote Access Stack

```
ttyx -server    →  cc-proxy-server.py  (port 9999, aggregate web page)
ttyx -r <name>  →  ttyd (per-session, dynamic port 17681+)
                           registered via POST /api/register → proxied at /t/<token>/
```

- `cc-proxy-server.py` — aggregate proxy with session index page, routes to ttyd/tmate backends
- `cc-remote-server.py` — pure-Python PTY WebSocket terminal server (alternative to ttyd)
- `cc-relay-server.py` — WebSocket relay proxy to a remote cc-term server
- `cc-tmate-manager.py` — tmate session manager with HTTP index server
- Registration tokens use `openssl rand -hex 12`

## Coding Conventions

- **4-space indentation** in both Bash and Python
- **Python: stdlib only** — no third-party dependencies
- **Constants:** `UPPER_SNAKE_CASE` (e.g., `CC_HOME`, `STATE_FILE`)
- **Functions:** `snake_case`
- **File naming:** hyphenated entry points in `bin/` (e.g., `cc-remote-server.py`)
- **macOS-first:** assumes `osascript`, `ipconfig`, `arch -arm64`, `pbcopy`, iTerm2, Homebrew. Do not introduce Linux-specific paths
- Inline Python snippets in Bash use `python3 -c` with env vars passed via exported names (e.g., `TOKEN="$token" python3 -c "import os; ..."`)

## Files Requiring Extra Care

- `config/bash_profile` — loaded live in every iTerm2 tab; changes affect all active sessions
- `config/tmux.conf` — uses isolated TPM plugin path `~/.ttyx/tmux/plugins`; keep `run '~/.ttyx/tmux/plugins/tpm/tpm'` as the last line
- `install.sh` — the macOS pre-flight check and `brew_run()` Rosetta 2 logic is intentional; don't simplify it
