# pyright: reportUnknownVariableType=false

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from tomllib import loads
from typing import get_args, get_origin

__all__ = ["nameless_config"]


@dataclass(eq=False, repr=False, slots=True)
class NamelessMetadata:
    version: str
    description: str
    support_server: str
    start_time: datetime = field(default_factory=datetime.now)


@dataclass(eq=False, repr=False, slots=True)
class NamelessRuntime:
    is_shutting_down: bool = False


@dataclass(eq=False, repr=False, slots=True)
class NamelessCommands:
    prefixes: set[str]
    ignores: list[str] = field(default_factory=list[str])

    def __post_init__(self):
        self.prefixes = set(self.prefixes)


@dataclass(eq=False, repr=False, slots=True)
class NamelessBlacklist:
    users: list[int] = field(default_factory=list[int])
    guilds: list[int] = field(default_factory=list[int])


@dataclass(eq=False, repr=False, slots=True)
class LavalinkHostSettings:
    auto_start: bool = field(default=False)
    auto_update: bool = field(default=False)


@dataclass(eq=False, repr=False, slots=True)
class LavalinkNode:
    host: str
    port: int
    password: str
    identifier: str = field(default="")
    secure: bool = False
    region: str | None = None

    def __post_init__(self):
        if not self.identifier:
            self.identifier = f"{self.host}:{self.port}"


@dataclass(eq=False, repr=False, slots=True)
class NamelessDevConfig:
    enabled: bool
    debug: bool
    server_sync_ids: list[int] = field(default_factory=list[int])


@dataclass(eq=False, repr=False, slots=True)
class NamelessWebRadio:
    enabled: bool = False
    dummy_guild_id: int | None = None
    category_tracker_id: int | None = None
    command_channel_id: int | None = None


@dataclass(eq=False, repr=False, slots=True)
class NamelessTelegramConfig:
    enabled: bool = False
    api_id: int = 0
    api_hash: str = ""
    bot_token: str = ""
    chat_id: int | str = 0


@dataclass(eq=False, repr=False, slots=True)
class NamelessMusicDownloaderConfig:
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


@dataclass(eq=False, repr=False, slots=True)
class NamelessChatbotConfig:
    enabled: bool = False
    base_url: str = "https://logfare.ai/v1"
    api_key: str = ""
    model: str = "economy/deepseek-v4.1-flash"
    temperature: float = 0.7
    system_prompt: str = ""
    chime_in_chance: float = 0.05
    cooldown_seconds: int = 45
    history_limit: int = 25
    default_trigger_names: list[str] = field(default_factory=lambda: ["nameless"])

    def __post_init__(self) -> None:
        if not self.api_key or self.api_key.startswith("${"):
            self.api_key = os.getenv("CHATBOT_API_KEY") or os.getenv("OPENAI_API_KEY") or ""


@dataclass(eq=False, repr=False, slots=True)
class NamelessConfig:
    nameless: NamelessMetadata
    command: NamelessCommands
    dev: NamelessDevConfig
    runtime: NamelessRuntime = field(default_factory=NamelessRuntime)
    blacklist: NamelessBlacklist = field(default_factory=NamelessBlacklist)
    lavalinks: list[LavalinkNode] = field(default_factory=list[LavalinkNode])
    lavalink_host_settings: LavalinkHostSettings = field(default_factory=LavalinkHostSettings)
    webradio: NamelessWebRadio = field(default_factory=NamelessWebRadio)
    telegram: NamelessTelegramConfig = field(default_factory=NamelessTelegramConfig)
    music_downloader: NamelessMusicDownloaderConfig = field(default_factory=NamelessMusicDownloaderConfig)
    chatbot: NamelessChatbotConfig = field(default_factory=NamelessChatbotConfig)

    def __post_init__(self):
        for key_name, value_type in self.__annotations__.items():
            value = getattr(self, key_name)

            if not isinstance(value, dict | list):
                continue

            origin = get_origin(value_type)
            if origin is list:
                args = get_args(value_type)
                if args and isinstance(value, list):
                    item_class = args[0]
                    if hasattr(item_class, "__dataclass_fields__"):
                        converted = [item_class(**item) if isinstance(item, dict) else item for item in value]
                        setattr(self, key_name, converted)

            elif isinstance(value, dict):
                if hasattr(value_type, "__dataclass_fields__"):
                    setattr(self, key_name, value_type(**value))


_base_path: Path = Path(__file__).parent.parent.absolute()
_cfg_path: Path = _base_path / "nameless.toml"
_example_cfg_path: Path = _base_path / "nameless.example.toml"
if not _cfg_path.exists():
    if not _example_cfg_path.exists():
        raise FileNotFoundError("Neither nameless.toml nor nameless.example.toml was found.")
    else:
        logging.warning("nameless.toml not found, using nameless.example.toml as fallback.")
        logging.warning("Please copy nameless.example.toml to nameless.toml and edit it with your settings.")
        _cfg_path = _example_cfg_path

with _cfg_path.open(encoding="utf-8") as f:
    _content: str = f.read()

nameless_config: NamelessConfig = NamelessConfig(**loads(_content))
