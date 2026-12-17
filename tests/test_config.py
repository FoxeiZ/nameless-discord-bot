from __future__ import annotations

import os
from pathlib import Path

import pytest
from nameless.config import (
    LavalinkHostSettings,
    LavalinkNode,
    NamelessChatbotConfig,
    NamelessCogConfig,
    NamelessCommands,
    NamelessConfig,
    NamelessDatabaseConfig,
    NamelessDownloaderLinksConfig,
    NamelessMusicConfig,
    NamelessMusicDownloaderConfig,
    NamelessWebRadio,
    NamelessWebRadioOAuth,
    NamelessWebRadioStation,
    ensure_webradio_session_secret,
    interpolate_env_vars,
    load_config,
    nameless_config,
)
from pydantic import ValidationError


def test_music_downloader_config_defaults() -> None:
    config = NamelessMusicDownloaderConfig()

    assert config.enabled is True
    assert config.download_root == "Downloads"
    assert config.audio_format == "opus"
    assert config.limits.max_playlist_items == 100
    assert config.network.js_runtime == ""
    assert config.network.cookies_file == ""
    assert config.network.proxy == ""
    assert config.network.socket_timeout == 20
    assert config.network.concurrent_fragments == 4
    assert config.metadata.enrich_metadata is False
    assert config.metadata.enrich_timeout == 5
    assert config.metadata.write_lrc_sidecar is False
    assert config.links.link_conversion is True
    assert config.links.link_match_threshold == 0.75
    assert config.links.link_candidate_limit == 5
    assert config.links.link_pick_margin == 0.10


def test_music_downloader_config_registered_on_singleton() -> None:
    assert isinstance(nameless_config.music_downloader, NamelessMusicDownloaderConfig)


def test_music_downloader_config_accepts_partial_override() -> None:
    config = NamelessMusicDownloaderConfig(
        audio_format="flac", links=NamelessDownloaderLinksConfig(link_match_threshold=0.9)
    )

    assert config.audio_format == "flac"
    assert config.links.link_match_threshold == 0.9
    assert config.limits.max_playlist_items == 100


def test_env_var_interpolation() -> None:
    os.environ["TEST_CONFIG_ENV_KEY"] = "interpolated_value"
    try:
        assert interpolate_env_vars("prefix_${TEST_CONFIG_ENV_KEY}_suffix") == "prefix_interpolated_value_suffix"
        assert interpolate_env_vars("${NONEXISTENT_VAR:-default_val}") == "default_val"
        assert interpolate_env_vars("${NONEXISTENT_VAR}") == ""
    finally:
        os.environ.pop("TEST_CONFIG_ENV_KEY", None)


def test_database_config_defaults_and_override() -> None:
    default_db = NamelessDatabaseConfig()
    assert default_db.url == "sqlite+aiosqlite:///nameless.db"
    assert default_db.echo is False

    custom_db = NamelessDatabaseConfig(url="postgresql+asyncpg://user:pass@localhost/db", echo=True)
    assert custom_db.url == "postgresql+asyncpg://user:pass@localhost/db"
    assert custom_db.echo is True


def test_commands_prefixes_set_coercion() -> None:
    commands = NamelessCommands(prefixes=["!", "n."])  # type: ignore[reportArgumentType]
    assert isinstance(commands.prefixes, set)
    assert "!" in commands.prefixes
    assert "n." in commands.prefixes


def test_lavalink_node_identifier_generation() -> None:
    node = LavalinkNode(host="127.0.0.1", port=2333, password="youshallnotpass")
    assert node.identifier == "127.0.0.1:2333"

    custom_node = LavalinkNode(
        host="127.0.0.1",
        port=2333,
        password="pass",
        identifier="primary-node",
    )
    assert custom_node.identifier == "primary-node"


def test_chatbot_config_api_key_env_fallback() -> None:
    os.environ["CHATBOT_API_KEY"] = "test-chatbot-key"
    try:
        cfg = NamelessChatbotConfig()
        assert cfg.api.api_key == "test-chatbot-key"
    finally:
        os.environ.pop("CHATBOT_API_KEY", None)


def test_is_cog_enabled_reads_the_cog_section() -> None:
    cfg = NamelessConfig()
    assert cfg.is_cog_enabled("music") is True

    cfg.music.enabled = False
    assert cfg.is_cog_enabled("music") is False
    assert cfg.is_cog_enabled("nameless.command.music") is False
    assert cfg.is_cog_enabled("general") is True


def test_is_cog_enabled_defaults_to_enabled_for_unknown_modules() -> None:
    cfg = NamelessConfig()
    assert cfg.is_cog_enabled("some_future_cog") is True
    assert cfg.is_cog_enabled("nameless.command.some_future_cog") is True


def test_is_cog_enabled_ignores_sections_that_are_not_cog_configs() -> None:
    # database has an enabled-like shape? it does not, so it must not be consulted
    cfg = NamelessConfig()
    cfg.database.echo = True
    assert cfg.is_cog_enabled("database") is True


def test_load_config_from_example(tmp_path: Path) -> None:
    example_path = Path(__file__).resolve().parent.parent / "nameless.example.toml"
    loaded = load_config(example_path)

    assert loaded.nameless.version == "2026.06.13"
    assert loaded.database.url.startswith("sqlite+aiosqlite:///")
    assert loaded.dev.enabled is True


def test_unknown_key_is_rejected() -> None:
    """A stale or misspelled key must fail the load, not be silently dropped."""
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"history_limit": 42}})


def test_old_flat_chatbot_key_is_rejected_after_the_split() -> None:
    with pytest.raises(ValidationError):
        NamelessChatbotConfig.model_validate({"base_url": "https://example.invalid/v1"})


def test_nested_chatbot_section_is_accepted() -> None:
    cfg = NamelessConfig.model_validate({"chatbot": {"api": {"model": "some-model"}, "history": {"history_limit": 42}}})

    assert cfg.chatbot.api.model == "some-model"
    assert cfg.chatbot.history.history_limit == 42


def test_unknown_key_in_a_nested_section_is_rejected() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"music_downloader": {"links": {"link_conversions": True}}})


def test_chatbot_tools_config_defaults() -> None:
    cfg = NamelessConfig().chatbot.tools

    assert cfg.enabled is False
    assert cfg.max_rounds == 3
    assert cfg.timeout_seconds == 10.0
    assert cfg.announce_tools is True
    assert cfg.search.provider_order == ["tavily", "langsearch"]
    assert cfg.search.max_results == 5


def test_chatbot_max_tokens_default_covers_a_reasoning_tool_call() -> None:
    assert NamelessChatbotConfig().api.max_tokens == 2048


def test_chatbot_api_reasoning_defaults() -> None:
    cfg = NamelessConfig().chatbot.api
    assert cfg.use_max_completion_tokens is False
    assert cfg.reasoning_effort == ""
    assert cfg.enable_thinking is False
    assert cfg.extra_body == {}


def test_chatbot_api_reasoning_valid_options() -> None:
    cfg = NamelessConfig.model_validate(
        {
            "chatbot": {
                "api": {
                    "use_max_completion_tokens": True,
                    "reasoning_effort": "medium",
                    "enable_thinking": True,
                    "extra_body": {"custom_param": 42},
                }
            }
        }
    )
    assert cfg.chatbot.api.use_max_completion_tokens is True
    assert cfg.chatbot.api.reasoning_effort == "medium"
    assert cfg.chatbot.api.enable_thinking is True
    assert cfg.chatbot.api.extra_body == {"custom_param": 42}

    # empty string and none represent disabled reasoning effort
    for disabled in ("", "none", None):
        cfg_disabled = NamelessConfig.model_validate({"chatbot": {"api": {"reasoning_effort": disabled}}})
        assert cfg_disabled.chatbot.api.reasoning_effort == disabled


def test_chatbot_api_reasoning_invalid_effort() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"api": {"reasoning_effort": "super_high"}}})


def test_chatbot_search_keys_fall_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "env-tavily")
    monkeypatch.setenv("LANGSEARCH_API_KEY", "env-langsearch")

    cfg = NamelessChatbotConfig()

    assert cfg.tools.search.tavily_api_key == "env-tavily"
    assert cfg.tools.search.langsearch_api_key == "env-langsearch"


def test_chatbot_tools_accepts_a_nested_override() -> None:
    cfg = NamelessConfig.model_validate({"chatbot": {"tools": {"enabled": True, "search": {"max_results": 9}}}})

    assert cfg.chatbot.tools.enabled is True
    assert cfg.chatbot.tools.search.max_results == 9


def test_chatbot_pacing_config_defaults() -> None:
    cfg = NamelessConfig().chatbot.pacing

    assert cfg.split_replies is True
    assert cfg.reply_debounce_seconds == 4.0
    assert cfg.max_reply_messages == 3
    assert cfg.max_reply_chars == 600
    assert cfg.density_window_seconds == 60.0
    assert cfg.ping_when_crowded is False
    assert cfg.typing_extend_seconds == 8.0
    assert cfg.typing_wait_multiplier == 3.0
    assert cfg.typing_max_wait_seconds == 30.0


def test_chatbot_pacing_rejects_a_negative_typing_extension() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"pacing": {"typing_extend_seconds": -1}}})


def test_chatbot_pacing_rejects_a_multiplier_below_one() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"pacing": {"typing_wait_multiplier": 0.5}}})


def test_chatbot_pacing_accepts_a_nested_override() -> None:
    cfg = NamelessConfig.model_validate(
        {"chatbot": {"pacing": {"reply_debounce_seconds": 0.5, "ping_when_crowded": True}}}
    )

    assert cfg.chatbot.pacing.reply_debounce_seconds == 0.5
    assert cfg.chatbot.pacing.ping_when_crowded is True


def test_chatbot_allowed_bot_ids_defaults_to_empty() -> None:
    assert NamelessConfig().chatbot.allowed_bot_ids == []


def test_chatbot_repeat_config_defaults() -> None:
    cfg = NamelessConfig().chatbot.repeat

    assert cfg.repeat_similarity_threshold == 0.85
    assert cfg.structural_repeat_jaccard == 0.3
    assert cfg.loop_shared_words == 2


def test_chatbot_retry_config_defaults() -> None:
    cfg = NamelessConfig().chatbot.api.retry

    assert cfg.max_attempts == 3
    assert cfg.status_codes == [408, 429, 500, 502, 503, 504]
    assert cfg.backoff_seconds == 1.0
    assert cfg.backoff_multiplier == 2.0
    assert cfg.max_backoff_seconds == 20.0
    assert cfg.respect_retry_after is True
    assert cfg.on_connection_error is True


def test_chatbot_retry_accepts_a_nested_override() -> None:
    cfg = NamelessConfig.model_validate({"chatbot": {"api": {"retry": {"max_attempts": 5, "backoff_seconds": 0.5}}}})

    assert cfg.chatbot.api.retry.max_attempts == 5
    assert cfg.chatbot.api.retry.backoff_seconds == 0.5


def test_unknown_key_in_the_retry_section_is_rejected() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"api": {"retry": {"retries": 5}}}})


def test_unknown_key_in_the_pacing_section_is_rejected() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"pacing": {"reply_debounce": 2.0}}})


def test_chatbot_pacing_rejects_a_non_positive_density_window() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"pacing": {"density_window_seconds": 0}}})


def test_unknown_key_in_the_tools_section_is_rejected() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"chatbot": {"tools": {"max_round": 3}}})


def test_music_host_settings_and_nodes_nesting() -> None:
    cfg = NamelessConfig.model_validate(
        {
            "music": {
                "host_settings": {"auto_start": True, "auto_update": False},
                "nodes": [{"host": "127.0.0.1", "port": 2333, "password": "pass"}],
            }
        }
    )
    assert cfg.music.host_settings.auto_start is True
    assert cfg.music.host_settings.auto_update is False
    assert cfg.music.host_settings.youtube_oauth_enabled is None
    assert cfg.music.host_settings.youtube_oauth_refresh_token == ""
    assert len(cfg.music.nodes) == 1
    assert cfg.music.nodes[0].identifier == "127.0.0.1:2333"


def test_music_host_settings_youtube_oauth_env_and_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YOUTUBE_OAUTH_REFRESH_TOKEN", "  1//env-token-AbC  ")
    monkeypatch.setenv("YOUTUBE_OAUTH_ENABLED", "false")

    from_env = LavalinkHostSettings()
    assert from_env.youtube_oauth_refresh_token == "1//env-token-AbC"
    assert from_env.youtube_oauth_enabled is False

    overridden = NamelessConfig.model_validate(
        {
            "music": {
                "host_settings": {
                    "youtube_oauth_enabled": True,
                    "youtube_oauth_refresh_token": " 1//toml-token ",
                }
            }
        }
    )
    assert overridden.music.host_settings.youtube_oauth_enabled is True
    assert overridden.music.host_settings.youtube_oauth_refresh_token == "1//toml-token"


def test_legacy_root_lavalink_keys_rejected() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"lavalink_host_settings": {"auto_start": True}})

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"lavalinks": [{"host": "127.0.0.1", "port": 2333, "password": "pass"}]})


def test_music_source_provider_defaults_and_override() -> None:
    defaults = NamelessMusicConfig()
    assert defaults.spotify_client_id == ""
    assert defaults.spotify_client_secret == ""
    assert defaults.apple_music is False

    cfg = NamelessConfig.model_validate(
        {
            "music": {
                "spotify_client_id": "sp-client-id",
                "spotify_client_secret": "sp-client-secret",
                "apple_music": True,
            }
        }
    )
    assert cfg.music.spotify_client_id == "sp-client-id"
    assert cfg.music.spotify_client_secret == "sp-client-secret"
    assert cfg.music.apple_music is True


def test_music_spotify_credentials_fall_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "env-spotify-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "env-spotify-secret")

    cfg = NamelessMusicConfig()

    assert cfg.spotify_client_id == "env-spotify-id"
    assert cfg.spotify_client_secret == "env-spotify-secret"


def test_music_resume_timeout_defaults_and_validation() -> None:
    defaults = NamelessMusicConfig()
    assert defaults.resume_timeout == 60

    overridden = NamelessConfig.model_validate({"music": {"resume_timeout": 180}})
    assert overridden.music.resume_timeout == 180

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"music": {"resume_timeout": -1}})


def test_music_snapshot_restore_ttl_defaults_and_validation() -> None:
    defaults = NamelessMusicConfig()
    assert defaults.snapshot_restore_ttl == 1800

    overridden = NamelessConfig.model_validate({"music": {"snapshot_restore_ttl": 0}})
    assert overridden.music.snapshot_restore_ttl == 0

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"music": {"snapshot_restore_ttl": -1}})


def test_webradio_config_defaults_and_cog_inheritance() -> None:
    defaults = NamelessWebRadio()
    assert isinstance(defaults, NamelessCogConfig)
    assert defaults.enabled is False
    assert defaults.host == "127.0.0.1"
    assert defaults.port == 8080
    assert defaults.public_base_url == ""
    assert defaults.ws_host == "127.0.0.1"
    assert defaults.ws_port == 8765
    assert defaults.ws_secret == ""
    assert defaults.max_listeners_per_guild == 16
    assert defaults.max_sse_clients_per_guild == 64
    assert defaults.restore_public_stations is False
    assert defaults.discovery_enabled is True
    assert isinstance(defaults.station, NamelessWebRadioStation)
    assert defaults.station.enabled is False
    assert defaults.station.guild_id == 0
    assert defaults.station.channel_id == 0
    assert defaults.station.seed_query == ""
    assert defaults.station.shuffle_seed is False
    assert defaults.station.text_channel_id == 0
    assert defaults.station.status_mode == "single_message"
    assert defaults.station.idle_pause_delay_seconds == 15
    assert defaults.station.stale_refresh_seconds == 3600
    assert defaults.station.public is True
    assert defaults.station.discoverable is True


def test_webradio_station_validation_and_example_toml() -> None:
    with pytest.raises(ValidationError):
        NamelessWebRadioStation(enabled=True, guild_id=0, channel_id=1234)

    with pytest.raises(ValidationError):
        NamelessWebRadioStation(enabled=True, guild_id=1234, channel_id=0)

    private_station = NamelessWebRadioStation(public=False, discoverable=True)
    assert private_station.public is False
    assert private_station.discoverable is False

    with pytest.raises(ValidationError):
        NamelessWebRadioStation(status_mode="invalid")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        NamelessWebRadioStation(idle_pause_delay_seconds=-1)

    with pytest.raises(ValidationError):
        NamelessWebRadioStation(stale_refresh_seconds=-1)

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"webradio": {"max_sse_clients_per_guild": 0}})

    example_cfg = load_config(Path("nameless.example.toml"))
    assert example_cfg.webradio.max_sse_clients_per_guild == 64
    assert example_cfg.webradio.restore_public_stations is False
    assert example_cfg.webradio.discovery_enabled is True
    assert example_cfg.webradio.station.enabled is False
    assert example_cfg.webradio.station.status_mode == "single_message"


def test_webradio_ws_secret_falls_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WEBRADIO_WS_SECRET", "env-ws-secret")

    cfg = NamelessWebRadio()

    assert cfg.ws_secret == "env-ws-secret"


def test_webradio_config_rejects_legacy_companion_keys_and_invalid_ports() -> None:
    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"webradio": {"dummy_guild_id": 123456}})

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"webradio": {"port": 0}})

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"webradio": {"ws_port": 70000}})

    with pytest.raises(ValidationError):
        NamelessConfig.model_validate({"webradio": {"max_listeners_per_guild": 0}})


def test_webradio_oauth_config_defaults_env_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = NamelessWebRadioOAuth()
    assert defaults.client_id == ""
    assert defaults.client_secret == ""
    assert defaults.session_secret == ""
    assert defaults.redirect_uri == ""
    assert defaults.session_ttl_seconds == 604800
    assert defaults.action_cooldown_seconds == 0.75

    example_cfg = load_config(Path("nameless.example.toml"))
    assert example_cfg.webradio.oauth.session_ttl_seconds == 604800
    assert example_cfg.webradio.oauth.action_cooldown_seconds == 0.75

    monkeypatch.setenv("DISCORD_OAUTH_CLIENT_ID", "client-123")
    monkeypatch.setenv("DISCORD_OAUTH_CLIENT_SECRET", "secret-456")
    monkeypatch.setenv("WEBRADIO_SESSION_SECRET", "session-789")
    env_cfg = NamelessWebRadio()
    assert env_cfg.oauth.client_id == "client-123"
    assert env_cfg.oauth.client_secret == "secret-456"
    assert env_cfg.oauth.session_secret == "session-789"

    monkeypatch.delenv("WEBRADIO_SESSION_SECRET")
    ephemeral_cfg = NamelessWebRadio()
    generated = ensure_webradio_session_secret(ephemeral_cfg)
    assert generated
    assert ensure_webradio_session_secret(ephemeral_cfg) == generated

    with pytest.raises(ValidationError):
        NamelessWebRadioOAuth(session_ttl_seconds=30)

    with pytest.raises(ValidationError):
        NamelessWebRadioOAuth(action_cooldown_seconds=-0.1)
