# pyright: reportUnknownVariableType=false

import logging
import os
import re
import secrets
import tomllib
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "LavalinkHostSettings",
    "LavalinkNode",
    "NamelessBaseModel",
    "NamelessBlacklist",
    "NamelessChatbotApiConfig",
    "NamelessChatbotChimeConfig",
    "NamelessChatbotConfig",
    "NamelessChatbotHistoryConfig",
    "NamelessChatbotPacingConfig",
    "NamelessChatbotRepeatConfig",
    "NamelessChatbotRetryConfig",
    "NamelessChatbotSecurityConfig",
    "NamelessChatbotToolsConfig",
    "NamelessChatbotToolsDiscordConfig",
    "NamelessChatbotToolsSearchConfig",
    "NamelessChatbotVisionConfig",
    "NamelessCogConfig",
    "NamelessCommands",
    "NamelessConfig",
    "NamelessDatabaseConfig",
    "NamelessDevConfig",
    "NamelessDownloaderLimitsConfig",
    "NamelessDownloaderLinksConfig",
    "NamelessDownloaderMetadataConfig",
    "NamelessDownloaderNetworkConfig",
    "NamelessMetadata",
    "NamelessMusicConfig",
    "NamelessMusicDownloaderConfig",
    "NamelessTelegramConfig",
    "NamelessToggleConfig",
    "NamelessWebRadio",
    "NamelessWebRadioOAuth",
    "NamelessWebRadioStation",
    "ensure_webradio_session_secret",
    "ensure_webradio_ws_secret",
    "interpolate_env_vars",
    "load_config",
    "nameless_config",
]

logger = logging.getLogger("nameless.config")

ENV_VAR_PATTERN: re.Pattern[str] = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")


def interpolate_env_vars(value: str) -> str:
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
    if isinstance(data, dict):
        return {k: _interpolate_data(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_interpolate_data(item) for item in data]
    if isinstance(data, str):
        return interpolate_env_vars(data)
    return data


class NamelessBaseModel(BaseModel):
    """Base model for all configuration containers with env variable interpolation.

    Unknown keys are rejected rather than ignored. With ``extra="ignore"`` a moved or
    misspelled key was dropped silently, so a stale ``base_url`` fell back to the default
    and quietly pointed the API client at the wrong endpoint. Failing the load is the
    intended behaviour.
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _interpolate_fields(cls, data: Any) -> Any:
        return _interpolate_data(data)


class NamelessMetadata(NamelessBaseModel):
    version: str = "1.0.0"
    description: str = ""
    support_server: str = ""


class NamelessCommands(NamelessBaseModel):
    prefixes: set[str] = Field(default_factory=lambda: {"n."})


class NamelessBlacklist(NamelessBaseModel):
    users: list[int] = Field(default_factory=list)
    guilds: list[int] = Field(default_factory=list)


class LavalinkHostSettings(NamelessBaseModel):
    auto_start: bool = False
    auto_update: bool = False
    youtube_oauth_enabled: bool | None = None
    youtube_oauth_refresh_token: str = ""

    @model_validator(mode="after")
    def _resolve_youtube_oauth(self) -> Self:
        if not self.youtube_oauth_refresh_token:
            self.youtube_oauth_refresh_token = os.getenv("YOUTUBE_OAUTH_REFRESH_TOKEN") or ""
        self.youtube_oauth_refresh_token = self.youtube_oauth_refresh_token.strip()
        if self.youtube_oauth_enabled is None:
            raw_enabled = (os.getenv("YOUTUBE_OAUTH_ENABLED") or "").strip().lower()
            if raw_enabled in {"1", "true", "yes", "on"}:
                self.youtube_oauth_enabled = True
            elif raw_enabled in {"0", "false", "no", "off"}:
                self.youtube_oauth_enabled = False
            elif raw_enabled:
                logger.warning("Ignoring unrecognized YOUTUBE_OAUTH_ENABLED value: %r", raw_enabled)
        return self


class LavalinkNode(NamelessBaseModel):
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
    enabled: bool = False
    debug: bool = False
    server_sync_ids: list[int] = Field(default_factory=list)


class NamelessDatabaseConfig(NamelessBaseModel):
    url: str = "sqlite+aiosqlite:///nameless.db"
    echo: bool = False


class NamelessCogConfig(NamelessBaseModel):
    enabled: bool = True


class NamelessToggleConfig(NamelessCogConfig):
    """A cog whose only setting is whether it is enabled.

    Used by sections that carry no fields of their own, so adding such a cog does
    not require a near-identical four-line class. A section that grows a real
    setting gets its own NamelessCogConfig subclass and this type is replaced for
    that one field.
    """


class NamelessWebRadioStation(NamelessBaseModel):
    enabled: bool = False
    guild_id: int = Field(default=0, ge=0)
    channel_id: int = Field(default=0, ge=0)
    seed_query: str = ""
    shuffle_seed: bool = False
    text_channel_id: int = Field(default=0, ge=0)
    status_mode: Literal["silent", "single_message"] = "single_message"
    idle_pause_delay_seconds: int = Field(default=15, ge=0)
    stale_refresh_seconds: int = Field(default=3600, ge=0)
    public: bool = True
    discoverable: bool = True

    @model_validator(mode="after")
    def _validate_station_fields(self) -> Self:
        if self.enabled and (self.guild_id <= 0 or self.channel_id <= 0):
            raise ValueError("station.guild_id and station.channel_id must be positive when station.enabled is true")
        if self.discoverable and not self.public:
            self.discoverable = False
        return self


class NamelessWebRadioOAuth(NamelessBaseModel):
    client_id: str = ""
    client_secret: str = ""
    session_secret: str = ""
    redirect_uri: str = ""
    session_ttl_seconds: int = Field(default=604800, ge=60)
    action_cooldown_seconds: float = Field(default=0.75, ge=0.0)

    @model_validator(mode="after")
    def _resolve_env_secrets(self) -> Self:
        if not self.client_id:
            self.client_id = os.getenv("DISCORD_OAUTH_CLIENT_ID") or ""
        if not self.client_secret:
            self.client_secret = os.getenv("DISCORD_OAUTH_CLIENT_SECRET") or ""
        if not self.session_secret:
            self.session_secret = os.getenv("WEBRADIO_SESSION_SECRET") or ""
        return self


class NamelessWebRadio(NamelessCogConfig):
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    public_base_url: str = ""
    ws_host: str = "127.0.0.1"
    ws_port: int = Field(default=8765, ge=1, le=65535)
    ws_secret: str = ""
    max_listeners_per_guild: int = Field(default=16, ge=1)
    max_sse_clients_per_guild: int = Field(default=64, ge=1)
    restore_public_stations: bool = False
    discovery_enabled: bool = True
    station: NamelessWebRadioStation = Field(default_factory=NamelessWebRadioStation)
    oauth: NamelessWebRadioOAuth = Field(default_factory=NamelessWebRadioOAuth)

    @model_validator(mode="after")
    def _resolve_ws_secret(self) -> Self:
        if not self.ws_secret:
            self.ws_secret = os.getenv("WEBRADIO_WS_SECRET") or ""
        return self


def ensure_webradio_ws_secret(config: NamelessWebRadio) -> str:
    if not config.ws_secret:
        config.ws_secret = secrets.token_urlsafe(32)
    return config.ws_secret


def ensure_webradio_session_secret(config: NamelessWebRadio) -> str:
    if not config.oauth.session_secret:
        config.oauth.session_secret = secrets.token_urlsafe(32)
    return config.oauth.session_secret


class NamelessTelegramConfig(NamelessBaseModel):
    enabled: bool = False
    api_id: int = 0
    api_hash: str = ""
    bot_token: str = ""
    chat_id: int | str = 0


class NamelessDownloaderLimitsConfig(NamelessBaseModel):
    max_playlist_items: int = 100
    max_duration_seconds: int = 3600
    max_file_size_mb: int = 500


class NamelessDownloaderNetworkConfig(NamelessBaseModel):
    js_runtime: str = ""
    cookies_file: str = ""
    proxy: str = ""
    socket_timeout: int = 20
    concurrent_fragments: int = 4


class NamelessDownloaderMetadataConfig(NamelessBaseModel):
    enrich_metadata: bool = False
    enrich_timeout: int = 5
    write_lrc_sidecar: bool = False


class NamelessDownloaderLinksConfig(NamelessBaseModel):
    link_conversion: bool = True
    link_match_threshold: float = 0.75
    link_candidate_limit: int = 5
    link_pick_margin: float = 0.10


class NamelessMusicDownloaderConfig(NamelessCogConfig):
    download_root: str = "Downloads"
    audio_format: str = "opus"
    limits: NamelessDownloaderLimitsConfig = Field(default_factory=NamelessDownloaderLimitsConfig)
    network: NamelessDownloaderNetworkConfig = Field(default_factory=NamelessDownloaderNetworkConfig)
    metadata: NamelessDownloaderMetadataConfig = Field(default_factory=NamelessDownloaderMetadataConfig)
    links: NamelessDownloaderLinksConfig = Field(default_factory=NamelessDownloaderLinksConfig)


class NamelessChatbotRetryConfig(NamelessBaseModel):
    """Retrying provider failures, and how long to wait between attempts.

    A retryable status uses the provider's own signal when it sends a usable one
    (``Retry-After`` or a rate-limit reset header); otherwise the configured delay
    applies, raised by ``backoff_multiplier`` after each attempt. A provider asking for
    longer than ``max_backoff_seconds`` is not retried, because the bot cannot hold a
    chat reply that long. ``max_attempts`` counts the first try, so 1 disables retrying.
    """

    max_attempts: int = Field(default=3, ge=1, le=10)
    status_codes: list[int] = Field(default_factory=lambda: [408, 429, 500, 502, 503, 504])
    backoff_seconds: float = Field(default=1.0, ge=0.0)
    backoff_multiplier: float = Field(default=2.0, ge=1.0)
    max_backoff_seconds: float = Field(default=20.0, ge=0.0)
    respect_retry_after: bool = True
    on_connection_error: bool = True


class NamelessChatbotApiConfig(NamelessBaseModel):
    """Endpoint and generation settings for the chatbot model.

    ``max_tokens`` must cover reasoning plus the response. The model spends reasoning
    before emitting a tool call, and at a very low budget the reasoning consumes the
    whole allowance and no tool call is produced at all; 512 is the documented floor
    below which tools silently stop working. A larger budget does not lengthen replies,
    which stay governed by the prompt's short-reply rule.

    ``request_timeout_seconds`` bounds one HTTP request to the provider. The SDK default
    is ten minutes, which outlives any chat reply: without a bound a hung provider leaves
    the typing indicator running and no retry ever starts, because no exception is raised.
    """

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    temperature: float = 0.7
    max_tokens: int = 2048
    use_max_completion_tokens: bool = False
    reasoning_effort: Literal["low", "medium", "high", "none", ""] | None = ""
    enable_thinking: bool = False
    extra_body: dict[str, object] = Field(default_factory=dict)
    request_timeout_seconds: float = Field(default=60.0, gt=0.0)
    retry: NamelessChatbotRetryConfig = Field(default_factory=NamelessChatbotRetryConfig)


class NamelessChatbotHistoryConfig(NamelessBaseModel):
    history_limit: int = 25
    persist_history: bool = True
    history_store_limit: int = 200
    # fetch recent channel history on the first message after a restart, so messages
    # sent while the bot was down are not missing from the conversation
    catch_up_on_start: bool = True


class NamelessChatbotRepeatConfig(NamelessBaseModel):
    """Anti-repetition thresholds and sampling penalties.

    ``loop_shared_words`` is how many content words two consecutive assistant turns must
    share, including at least one distinctive word the bot itself introduced, before the
    next request is told to change direction. Set it to 0 to disable the loop-break check.
    """

    repeat_similarity_threshold: float = 0.85
    repeat_context_turns: int = 3
    structural_repeat_jaccard: float = Field(default=0.3, ge=0.0, le=1.0)
    loop_shared_words: int = Field(default=2, ge=0)
    frequency_penalty: float = Field(default=0.3, ge=-2.0, le=2.0)
    presence_penalty: float = Field(default=0.3, ge=-2.0, le=2.0)


class NamelessChatbotChimeConfig(NamelessBaseModel):
    chime_in_chance: float = 0.05
    chime_max_chance: float = Field(default=0.8, ge=0.0, le=1.0)
    cooldown_seconds: int = 45


class NamelessChatbotVisionConfig(NamelessBaseModel):
    vision: bool = True
    image_max_bytes: int = 8_000_000
    image_fetch_timeout: float = 10.0


class NamelessChatbotPacingConfig(NamelessBaseModel):
    """Reply timing: debounce, burst splitting, and density-aware threading.

    ``max_reply_messages`` counts the interim announcement, so a tool reply with an
    interim line and the default of three sends at most two reply parts.

    ``reply_debounce_seconds`` defaults to four seconds, which live testing showed is
    enough to fold a typed burst into one reply.

    Typing events extend a queued reply so a burst still being typed is not cut off.
    Discord repeats the event about every ten seconds and never reports when typing
    stopped, so the wait is bounded: ``typing_wait_multiplier`` times the debounce, and
    never beyond ``typing_max_wait_seconds``. ``typing_extend_seconds`` of zero disables
    the extension entirely.
    """

    split_replies: bool = True
    reply_debounce_seconds: float = Field(default=4.0, ge=0.0)
    max_reply_messages: int = Field(default=3, ge=1)
    max_reply_chars: int = Field(default=600, ge=0)
    density_window_seconds: float = Field(default=60.0, gt=0.0)
    ping_when_crowded: bool = False
    typing_extend_seconds: float = Field(default=8.0, ge=0.0)
    typing_wait_multiplier: float = Field(default=3.0, ge=1.0)
    typing_max_wait_seconds: float = Field(default=30.0, gt=0.0)


class NamelessChatbotToolsSearchConfig(NamelessBaseModel):
    provider_order: list[str] = Field(default_factory=lambda: ["tavily", "langsearch"])
    max_results: int = Field(default=5, ge=1, le=20)
    tavily_api_key: str = ""
    langsearch_api_key: str = ""

    @model_validator(mode="after")
    def _resolve_search_keys(self) -> Self:
        if not self.tavily_api_key:
            self.tavily_api_key = os.getenv("TAVILY_API_KEY") or ""
        if not self.langsearch_api_key:
            self.langsearch_api_key = os.getenv("LANGSEARCH_API_KEY") or ""
        return self


class NamelessChatbotToolsDiscordConfig(NamelessBaseModel):
    enabled: bool = False
    max_members_listed: int = Field(default=10, ge=1, le=25)


class NamelessChatbotToolsConfig(NamelessBaseModel):
    enabled: bool = False
    max_rounds: int = Field(default=3, ge=1, le=10)
    timeout_seconds: float = 10.0
    announce_tools: bool = True
    search: NamelessChatbotToolsSearchConfig = Field(default_factory=NamelessChatbotToolsSearchConfig)
    discord: NamelessChatbotToolsDiscordConfig = Field(default_factory=NamelessChatbotToolsDiscordConfig)


class NamelessChatbotSecurityConfig(NamelessBaseModel):
    enabled: bool = True
    anti_jailbreak: bool = True
    anti_exfiltration: bool = True


class NamelessChatbotConfig(NamelessCogConfig):
    enabled: bool = False
    persona: str = "gremlin"
    system_prompt: str = ""
    default_trigger_names: list[str] = Field(default_factory=lambda: ["nameless"])
    allowed_bot_ids: list[int] = Field(default_factory=list[int])
    session_timeout_seconds: float = 30.0
    api: NamelessChatbotApiConfig = Field(default_factory=NamelessChatbotApiConfig)
    history: NamelessChatbotHistoryConfig = Field(default_factory=NamelessChatbotHistoryConfig)
    repeat: NamelessChatbotRepeatConfig = Field(default_factory=NamelessChatbotRepeatConfig)
    chime: NamelessChatbotChimeConfig = Field(default_factory=NamelessChatbotChimeConfig)
    vision: NamelessChatbotVisionConfig = Field(default_factory=NamelessChatbotVisionConfig)
    pacing: NamelessChatbotPacingConfig = Field(default_factory=NamelessChatbotPacingConfig)
    tools: NamelessChatbotToolsConfig = Field(default_factory=NamelessChatbotToolsConfig)
    security: NamelessChatbotSecurityConfig = Field(default_factory=NamelessChatbotSecurityConfig)

    @model_validator(mode="after")
    def _resolve_api_key(self) -> Self:
        if not self.api.api_key:
            self.api.api_key = os.getenv("CHATBOT_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        return self


class NamelessMusicConfig(NamelessCogConfig):
    auto_pause: bool = True
    auto_disconnect_timeout: int = 300
    resume_timeout: int = Field(default=60, ge=0)
    snapshot_restore_ttl: int = Field(default=1800, ge=0)
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    apple_music: bool = False
    host_settings: LavalinkHostSettings = Field(default_factory=LavalinkHostSettings)
    nodes: list[LavalinkNode] = Field(default_factory=list)

    @model_validator(mode="after")
    def _resolve_spotify_credentials(self) -> Self:
        if not self.spotify_client_id:
            self.spotify_client_id = os.getenv("SPOTIFY_CLIENT_ID") or ""
        if not self.spotify_client_secret:
            self.spotify_client_secret = os.getenv("SPOTIFY_CLIENT_SECRET") or ""
        return self


class NamelessConfig(NamelessBaseModel):
    nameless: NamelessMetadata = Field(default_factory=NamelessMetadata)
    command: NamelessCommands = Field(default_factory=NamelessCommands)
    dev: NamelessDevConfig = Field(default_factory=NamelessDevConfig)
    database: NamelessDatabaseConfig = Field(default_factory=NamelessDatabaseConfig)
    blacklist: NamelessBlacklist = Field(default_factory=NamelessBlacklist)
    webradio: NamelessWebRadio = Field(default_factory=NamelessWebRadio)
    telegram: NamelessTelegramConfig = Field(default_factory=NamelessTelegramConfig)
    music_downloader: NamelessMusicDownloaderConfig = Field(default_factory=NamelessMusicDownloaderConfig)
    chatbot: NamelessChatbotConfig = Field(default_factory=NamelessChatbotConfig)
    music: NamelessMusicConfig = Field(default_factory=NamelessMusicConfig)
    honeypot: NamelessToggleConfig = Field(default_factory=NamelessToggleConfig)
    general: NamelessToggleConfig = Field(default_factory=NamelessToggleConfig)
    owner: NamelessToggleConfig = Field(default_factory=NamelessToggleConfig)
    test: NamelessToggleConfig = Field(default_factory=NamelessToggleConfig)

    def is_cog_enabled(self, cog_name: str) -> bool:
        """Whether the cog is enabled, judged by its own config section.

        The section name is the module's last path component. That coupling is
        enforced by the contract test in tests/test_cog_contract.py, which fails
        if a cog module has no matching section, so a rename cannot silently
        detach a cog from its configuration.
        """
        section = getattr(self, cog_name.rsplit(".", maxsplit=1)[-1], None)
        if isinstance(section, NamelessCogConfig):
            return section.enabled
        return True


def load_config(path: Path | str | None = None) -> NamelessConfig:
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
