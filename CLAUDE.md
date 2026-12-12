# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Project Is

**owo-dusk** is a Discord selfbot (v2.5.0) that automates gameplay for the OwO Discord bot game. It uses `discord.py-self` (an unofficial library enabling selfbot behavior), a Flask web dashboard, and a cog-based extension system.

## Running the Bot

```bash
python uwu.py
```

**Initial setup** (first-time or adding tokens):
```bash
python setup.py
```

The installers (`install.bat` on Windows, `install.sh` on Linux/Termux) handle dependency installation and invoke `setup.py` automatically.

No test suite or linter configuration exists in this project.

## Architecture

### Entry Point: `uwu.py`
The main `MyClient` class (subclasses `discord.Client` from discord.py-self) initializes everything:
- Loads all configuration from `config/` on startup
- Dynamically loads all cogs from `cogs/`
- Starts the Flask dashboard (`website/website.py`) in a background thread on port 1200
- Manages the token list from `tokens.txt` (one token per line)

### Cog System (`cogs/`)
Each file in `cogs/` is a discord.py-self `Cog` extension that handles a specific game feature (hunt, battle, boss, army, quest, captcha, etc.). All cogs inherit from `BaseCog` in `cogs/_BASE.py` which provides shared type hints and references to the client.

### Configuration System (`config/`)
- **`global_settings.json`** — Main bot-wide settings (offline status, typing indicator, webhook config, captcha routing, channel switcher)
- **`settings.json`** — Per-account settings (startup delay, command delay, prefix behavior)
- **`misc.json`** — Command priorities, logging verbosity, debug flags
- **`captcha.toml`** — Captcha solver configuration and API keys (image OCR vs. hCaptcha service)
- **`danger.toml`** — High-risk operation settings
- **`webhookContent.json`** — Discord webhook notification message templates

Configuration data models and validators live in `utils/configs/`.

### Database Layer (`database/`)
SQLite database accessed via `aiosqlite`, opened in WAL mode. `database/worker.py` runs database operations on a dedicated worker thread to avoid blocking the async event loop.

### Utilities (`utils/`)
- **`captcha_solver/`** — Image-based OCR captcha solving and hCaptcha API service integration
- **`image_to_text/`** — OCR and quest image parsing
- **`quest_helper/`** — Quest automation logic
- **`notification.py`** — OS-level desktop/audio notifications (platform-aware via `utils/system.py`)
- **`webhook.py`** — Discord webhook sender for external notifications
- **`misspell.py`** — Intentional word scrambling (anti-detection measure)

### Web Dashboard (`website/`)
Flask app exposing a REST API and HTML dashboard. Serves status info, logs, and config. Runs concurrently with the bot via threading.

### Component System (`components_v2/`)
Custom handler for Discord message components (buttons, select menus) used by the OwO bot's interactive responses.

## Key Conventions

- **Commit prefixes**: `feat:`, `fix:`, `chore:`, `refactor:` (per `CONTRIBUTING.md`)
- **Branches**: `beta` for new features, `main` for bugfixes only
- **Platform detection**: Code in `utils/system.py` branches behavior for Windows, Linux, and Termux (Android). Termux requires special package handling (numpy, pillow, onnxruntime installed via pip from local wheels, not PyPI).
- **Tokens**: Stored in `tokens.txt`, one Discord token per line. Never commit this file.
- **Async pattern**: The bot is async (discord.py-self event loop); database calls go through the worker thread; Flask runs in a separate OS thread.
