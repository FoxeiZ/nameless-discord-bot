<div align="center">

# nameless\*

![nameless_banner](https://github.com/team-nameless/nameless-discord-bot/assets/41561710/39c47b08-5314-42de-8f27-56aca838973f)

**Modular Discord bot with Lavalink v4 music playback, multi-provider music downloading, AI chat & vision, and server utilities**

[![CI](https://img.shields.io/github/actions/workflow/status/team-nameless/nameless-discord-bot/nameless.yml?branch=main&logo=github&label=CI)](https://github.com/team-nameless/nameless-discord-bot/actions/workflows/nameless.yml)
[![Python](https://img.shields.io/badge/Python-3.12%20%7C%203.13-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Code Style](https://img.shields.io/badge/Code%20Style-Ruff%20%2B%20Pyright-orange?logo=ruff&logoColor=white)](pyproject.toml)
[![License](https://img.shields.io/github/license/team-nameless/nameless-discord-bot?color=blue)](LICENSE.md)

</div>

---

### About & Disclaimer

> [!NOTE]
> Derived from [original nameless\*](https://github.com/FoxeiZ/nameless) and inspired by [Lilia](https://github.com/Swyreee/Lilia), maintained with [collaborative contributions](https://github.com/team-nameless/nameless-discord-bot/graphs/contributors) and AI-assisted code auditing and refactoring.
>
> Subsystems such as embedded Lavalink supervision, SponsorBlock/chapter tracking, external download uploaders, and LLM function-calling depend on third-party APIs and external binaries. Review `nameless.toml` carefully and test in a development guild before production use.

---

### Introduction

`nameless` is an async `discord.py` bot built with `uv`, strict Pyright typing, `SQLModel` + `Alembic` database migrations (`sqlite+aiosqlite` by default), and a single Pydantic-validated `nameless.toml` configuration supporting `${ENV_VAR:-default}` interpolation.

Commands are modular and strictly gated by configuration: each cog under `nameless/command/` (`music`, `music_downloader`, `chatbot`, `honeypot`, `general`, `owner`, `test`) is enabled or disabled via its matching `[section]` in `nameless.toml`, allowing unused subsystems to be left completely unloaded.

---

### Features & Usage

Most commands are registered as Discord hybrid commands and respond to both `/command` slash invocations and text prefixes (`n.` by default, plus `nl.`).

<details>
<summary>Music Player (Lavalink v4 &amp; Pomice)</summary>

- **Playback & Queue:** `/play` (`youtube`, `ytmusic`, `soundcloud`, HTTP URLs, Spotify & Apple Music with credentials/config), `/pause`, `/resume`, `/skip`, `/voteskip`, `/stop`, `/queue` (paginated view + `export` text file), `/shuffle`, `/loop`, `/remove`, `/move`, `/swap`, `/jump`, `/seek`, `/volume`, `/current`, `/info`, `/history`.
- **Audio Presets & DSP Filters:** `/filter preset` (`flat`, `bassboost`, `nightcore`, `vaporwave`, `lofi`, `8d`, `metal`, `piano`), `/filter equalizer` (interactive 15-band EQ modal), plus `/filter speed`, `rotation`, `karaoke`, `lowpass`, `tremolo`, `vibrato`, `distortion`, `channelmix`, and `reset`.
- **Interactive Controls, SponsorBlock & Chapters:** Interactive Now Playing control views, Options menu, YouTube chapter navigation, SponsorBlock category presets/custom sync with footer time-saved tracking, and `/stats` (`overview`, `guild`, `me`, `node` live telemetry).
- **Persistence & Embedded Node Lifecycle:** Per-guild defaults (`/settings autoplay`, `autoplay_refresh`, `auto_disconnect`, `defaults`, `sponsorblock`), voice gateway recovery with Lavalink v4 session resumption, and optional automatic `Lavalink.jar` download/startup/update via `[music.host_settings]`.

</details>

<details>
<summary>Music Downloader (yt-dlp, Mutagen &amp; Link Conversion)</summary>

- **Command:** `/download` (alias `dl`) resolves search queries, single tracks, playlists/albums, and cross-platform links.
- **Link Conversion:** Resolves tracks from `open.spotify.com`, `deezer.com`, `music.apple.com`, `tidal.com`, and `qobuz.com` against audio search candidates with configurable match thresholds (`[music_downloader.links]`).
- **Tagging & Lyrics:** Embeds track metadata and optional synced/plain lyrics via `mutagen` (with optional `.lrc` sidecar export).
- **Upload Providers:** Uploads single tracks or packaged archives to `telegram` (Pyrofork), `catbox`, `litterbox`, `uguu`, or `rokket`.

</details>

<details>
<summary>AI Chatbot (OpenAI-Compatible Chat, Vision &amp; Tools)</summary>

- **Conversations & Personas:** Configurable persona presets (`gremlin`, `deadpan`, `dork`) or custom system prompts, database-backed per-channel history with startup catch-up, repeat suppression, vision image inspection, and typing-aware reply debounce/splitting.
- **Triggering & Moderation Controls:** Manage active channel, bot trigger nicknames, and ambient chime words via `/chatbot channel`, `/chatbot nickname`, `/chatbot chime`, and `/chatbot status`.
- **Privacy & Hardening:** Per-user opt-in/opt-out controls (`/chatbot privacy`) plus configurable anti-jailbreak and anti-exfiltration prompt rules (`[chatbot.security]`).
- **Function Calling Tools:** Optional web search (`tavily`, `langsearch`) and read-only Discord server/member/channel lookups bounded by `[chatbot.tools].max_rounds`.

</details>

<details>
<summary>Moderation &amp; Utilities</summary>

- **Honeypot:** `/honeypot activate` and `/honeypot deactivate` create and manage a spam-bait text channel that deletes messages and bans non-bot senders.
- **Server &amp; User Info:** `/user`, `/guild`, and `/nameless` embeds.
- **Owner Controls:** `/sync` (`guild`, `global`, or guild ID), `/reload_commands` (respecting `REQUIRES_FULL_RESTART` on stateful cogs), `/restart`, `/shutdown`, and `/wipe_commands`.

</details>

---

### Requirements & Compatibility

Targets **Python 3.12 and 3.13** managed with [uv](https://docs.astral.sh/uv/).

> [!TIP]
> Optional feature dependencies are declared as extras in `pyproject.toml` (`music`, `download`, `radio`, `test`). Install everything with `uv sync --all-extras`, or install only the extras your enabled cogs need.

<details>
<summary>External binaries, Discord intents &amp; environment variables</summary>

- **Discord Privileged Intents:** `Nameless` enables `message_content` and `members` intents in `nameless/nameless.py`. Both must be enabled in the Discord Developer Portal for your bot application.
- **Java Runtime:** Required when `[music.host_settings].auto_start = true` to run the embedded `Lavalink.jar` process.
- **FFmpeg (and optional JS runtime):** Required by `music_downloader` / audio post-processing; `yt-dlp` also supports `node`, `deno`, or `bun` configured via `[music_downloader.network].js_runtime`.
- **Environment Variables (`.env`):**
  - `TOKEN` — Discord bot token (**required**)
  - `DATABASE_URL` — Async SQLAlchemy connection URL (defaults to `sqlite+aiosqlite:///nameless.db`)
  - `CHATBOT_API_KEY` / `OPENAI_API_KEY` — API key for `[chatbot.api]`
  - `TAVILY_API_KEY` / `LANGSEARCH_API_KEY` — Optional keys for `[chatbot.tools.search]`
  - `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` — Optional Spotify API credentials for `[music]`

</details>

---

### Installation

1. Clone the repository:
   ```bash
   git clone https://github.com/team-nameless/nameless-discord-bot.git
   cd nameless-discord-bot
   ```
2. Install Python dependencies:
   ```bash
   uv sync --all-extras
   ```
3. Create `.env` with your Discord bot token:
   ```env
   TOKEN=your_discord_bot_token
   ```
4. Copy `nameless.example.toml` to `nameless.toml` and configure the modules you want enabled.
5. Start the bot (Alembic migrations run automatically on startup, and embedded Lavalink downloads/starts if `auto_start = true`):
   ```bash
   uv run python bootstrapper.py
   ```

---

### Development & Testing

#### Prerequisites

- [uv](https://docs.astral.sh/uv/) (Python 3.12+)
- Java (for embedded Lavalink music testing)
- FFmpeg (optional for running audio/download tests; tests pass `--skip-ffmpeg` when absent)

#### Commands

```bash
# run the bot directly
uv run python bootstrapper.py

# run with the file-watching development supervisor (restarts on nameless/ or config edits)
uv run python dev.py

# apply database migrations manually if needed
uv run alembic upgrade head

# verify formatting, linting, and strict type checks
uv run ruff check --no-fix .
uv run ruff format --check .
uv run pyright

# run test suite (or skip tests that require ffmpeg)
uv run pytest
uv run pytest --skip-ffmpeg
```

---

### Credits

This project builds on and draws inspiration from:

- [original nameless\*](https://github.com/FoxeiZ/nameless) & [Lilia](https://github.com/Swyreee/Lilia): Original bot foundations and command design.
- [discord.py](https://pypi.org/project/discord-py/): Python Discord API wrapper.
- [Lavalink](https://github.com/lavalink-devs/Lavalink) & [Pomice](https://pypi.org/project/pomice/): Audio streaming server and Python client (`youtube-plugin` and `sponsorblock-plugin`).
- [SQLModel](https://pypi.org/project/sqlmodel/) & [Alembic](https://pypi.org/project/alembic/): Async database models and schema migrations.
- [yt-dlp](https://pypi.org/project/yt-dlp/), [Mutagen](https://pypi.org/project/mutagen/), and [Pyrofork](https://pypi.org/project/pyrofork/): Media resolution, audio tagging, and Telegram uploads.
- [OpenAI Python SDK](https://pypi.org/project/openai/): Async client for OpenAI-compatible chat and vision completions.
