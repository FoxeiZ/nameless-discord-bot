# pyright: reportUnknownVariableType=false

import logging
import os
import re
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "LavalinkHostSettings",
    "LavalinkNode",
    "NamelessBaseModel",
    "NamelessBlacklist",
    "NamelessChatbotConfig",
    "NamelessCogConfig",
    "NamelessCommands",
    "NamelessConfig",
    "NamelessCrossoverConfig",
    "NamelessDatabaseConfig",
    "NamelessDevConfig",
    "NamelessGeneralConfig",
    "NamelessHoneypotConfig",
    "NamelessMaimaiConfig",
    "NamelessMetadata",
    "NamelessMusicConfig",
    "NamelessMusicDownloaderConfig",
    "NamelessOwnerConfig",
    "NamelessRuntime",
    "NamelessTelegramConfig",
    "NamelessTestConfig",
    "NamelessWebRadio",
    "interpolate_env_vars",
    "load_config",
    "nameless_config",
]

logger = logging.getLogger("nameless.config")

ENV_VAR_PATTERN: re.Pattern[str] = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")


def interpolate_env_vars(value: str) -> str:
    """Interpolate environment variables in a string with optional default values."""

    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        default_val = match.group(2)
        env_val = os.getenv(var_name)
        if env_val is not None and env_val != "":
            return env_val
        if default_val is not None:
            return default_val
        return ""

    return ENV_VAR_PATTERN.sub(_replace, value)


def _interpolate_data(data: Any) -> Any:
    """Recursively interpolate environment variables in dictionaries, lists, and strings."""
    if isinstance(data, dict):
        return {k: _interpolate_data(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_interpolate_data(item) for item in data]
    if isinstance(data, str):
        return interpolate_env_vars(data)
    return data


class NamelessBaseModel(BaseModel):
    """Base model for all configuration containers with env variable interpolation."""

    model_config = ConfigDict(extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _interpolate_fields(cls, data: Any) -> Any:
        return _interpolate_data(data)


class NamelessMetadata(NamelessBaseModel):
    """General metadata for the bot instance."""

    version: str = "1.0.0"
    description: str = ""
    support_server: str = ""
    start_time: datetime = Field(default_factory=lambda: datetime.now(UTC))


class NamelessRuntime(NamelessBaseModel):
    """Runtime flags preserved for backwards compatibility."""

    is_shutting_down: bool = False


class NamelessCommands(NamelessBaseModel):
    """Command system settings."""

    prefixes: set[str] = Field(default_factory=lambda: {"n."})
    ignores: list[str] = Field(default_factory=list)


class NamelessBlacklist(NamelessBaseModel):
    """User and guild blacklist configurations."""

    users: list[int] = Field(default_factory=list)
    guilds: list[int] = Field(default_factory=list)


class LavalinkHostSettings(NamelessBaseModel):
    """Settings for host-managed Lavalink nodes."""

    auto_start: bool = False
    auto_update: bool = False


class LavalinkNode(NamelessBaseModel):
    """Remote or local Lavalink node connection details."""

    host: str
    port: int
    password: str
    identifier: str = ""
    secure: bool = False
    region: str | None = None

    @model_validator(mode="after")
    def _set_identifier(self) -> Self:
        if not self.identifier:
            self.identifier = f"{self.host}:{self.port}"
        return self


class NamelessDevConfig(NamelessBaseModel):
    """Development mode and debug flags."""

    enabled: bool = False
    debug: bool = False
    server_sync_ids: list[int] = Field(default_factory=list)


class NamelessDatabaseConfig(NamelessBaseModel):
    """Database persistence configuration."""

    url: str = "sqlite+aiosqlite:///nameless.db"
    echo: bool = False


class NamelessWebRadio(NamelessBaseModel):
    """WebRadio streaming configuration."""

    enabled: bool = False
    dummy_guild_id: int | None = None
    category_tracker_id: int | None = None
    command_channel_id: int | None = None


class NamelessTelegramConfig(NamelessBaseModel):
    """Telegram client credentials and channel destinations."""

    enabled: bool = False
    api_id: int = 0
    api_hash: str = ""
    bot_token: str = ""
    chat_id: int | str = 0


class NamelessMusicDownloaderConfig(NamelessBaseModel):
    """Settings for the music downloader subsystem."""

    enabled: bool = True
    download_root: str = "Downloads"
    audio_format: str = "opus"
    max_playlist_items: int = 100
    js_runtime: str = ""
    cookies_file: str = ""
    proxy: str = ""
    socket_timeout: int = 20
    concurrent_fragments: int = 4
    enrich_metadata: bool = False
    enrich_timeout: int = 5
    write_lrc_sidecar: bool = False
    link_conversion: bool = True
    link_match_threshold: float = 0.75
    link_candidate_limit: int = 5
    link_pick_margin: float = 0.10


class NamelessChatbotConfig(NamelessBaseModel):
    """AI chatbot integration parameters."""

    enabled: bool = False
    base_url: str = "https://logfare.ai/v1"
    api_key: str = ""
    model: str = "economy/deepseek-v4.1-flash"
    temperature: float = 0.7
    system_prompt: str = ""
    chime_in_chance: float = 0.05
    cooldown_seconds: int = 45
    history_limit: int = 25
    default_trigger_names: list[str] = Field(default_factory=lambda: ["nameless"])

    @model_validator(mode="after")
    def _resolve_api_key(self) -> Self:
        if not self.api_key:
            self.api_key = os.getenv("CHATBOT_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        return self


class NamelessCogConfig(NamelessBaseModel):
    """Base toggleable configuration for cogs."""

    enabled: bool = True


class NamelessMusicConfig(NamelessCogConfig):
    """Music player cog configuration."""


class NamelessCrossoverConfig(NamelessCogConfig):
    """Cross-guild chat relay cog configuration."""


class NamelessHoneypotConfig(NamelessCogConfig):
    """Honeypot moderation cog configuration."""


class NamelessMaimaiConfig(NamelessCogConfig):
    """Maimai profile scraper cog configuration."""


class NamelessGeneralConfig(NamelessCogConfig):
    """General utility commands configuration."""


class NamelessOwnerConfig(NamelessCogConfig):
    """Owner administrative commands configuration."""


class NamelessTestConfig(NamelessCogConfig):
    """Test commands configuration."""


class NamelessConfig(NamelessBaseModel):
    """Root configuration tree for the nameless discord bot."""

    nameless: NamelessMetadata = Field(default_factory=NamelessMetadata)
    command: NamelessCommands = Field(default_factory=NamelessCommands)
    dev: NamelessDevConfig = Field(default_factory=NamelessDevConfig)
    database: NamelessDatabaseConfig = Field(default_factory=NamelessDatabaseConfig)
    runtime: NamelessRuntime = Field(default_factory=NamelessRuntime)
    blacklist: NamelessBlacklist = Field(default_factory=NamelessBlacklist)
    lavalinks: list[LavalinkNode] = Field(default_factory=list)
    lavalink_host_settings: LavalinkHostSettings = Field(default_factory=LavalinkHostSettings)
    webradio: NamelessWebRadio = Field(default_factory=NamelessWebRadio)
    telegram: NamelessTelegramConfig = Field(default_factory=NamelessTelegramConfig)
    music_downloader: NamelessMusicDownloaderConfig = Field(default_factory=NamelessMusicDownloaderConfig)
    chatbot: NamelessChatbotConfig = Field(default_factory=NamelessChatbotConfig)
    music: NamelessMusicConfig = Field(default_factory=NamelessMusicConfig)
    crossover: NamelessCrossoverConfig = Field(default_factory=NamelessCrossoverConfig)
    honeypot: NamelessHoneypotConfig = Field(default_factory=NamelessHoneypotConfig)
    maimai: NamelessMaimaiConfig = Field(default_factory=NamelessMaimaiConfig)
    general: NamelessGeneralConfig = Field(default_factory=NamelessGeneralConfig)
    owner: NamelessOwnerConfig = Field(default_factory=NamelessOwnerConfig)
    test: NamelessTestConfig = Field(default_factory=NamelessTestConfig)

    def is_cog_enabled(self, cog_name: str) -> bool:
        """Check whether a cog is enabled via configuration or blacklist."""
        normalized = cog_name.lower().replace("nameless.command.", "").replace("command.", "")
        if normalized in self.command.ignores or cog_name in self.command.ignores:
            return False
        cog_attr = getattr(self, normalized, None)
        if cog_attr is not None and hasattr(cog_attr, "enabled"):
            return bool(cog_attr.enabled)
        return True


def load_config(path: Path | str | None = None) -> NamelessConfig:
    """Load configuration from a TOML file with environment variable interpolation."""
    target_path: Path | None = Path(path).resolve() if path is not None else None

    if target_path is None:
        base_path = Path(__file__).resolve().parent.parent
        candidate = base_path / "nameless.toml"
        example_candidate = base_path / "nameless.example.toml"

        if candidate.exists():
            target_path = candidate
        elif example_candidate.exists():
            logger.warning("nameless.toml not found, using nameless.example.toml as fallback.")
            logger.warning("Please copy nameless.example.toml to nameless.toml and edit it with your settings.")
            target_path = example_candidate
        else:
            raise FileNotFoundError("Neither nameless.toml nor nameless.example.toml was found.")

    with target_path.open("rb") as f:
        raw_dict = tomllib.load(f)

    return NamelessConfig.model_validate(raw_dict)


nameless_config: NamelessConfig = load_config()
