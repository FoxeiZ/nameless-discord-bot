from __future__ import annotations

import os
from pathlib import Path

from nameless.config import (
    LavalinkNode,
    NamelessChatbotConfig,
    NamelessCommands,
    NamelessConfig,
    NamelessDatabaseConfig,
    NamelessMusicDownloaderConfig,
    interpolate_env_vars,
    load_config,
    nameless_config,
)


def test_music_downloader_config_defaults() -> None:
    config = NamelessMusicDownloaderConfig()

    assert config.enabled is True
    assert config.download_root == "Downloads"
    assert config.audio_format == "opus"
    assert config.max_playlist_items == 100
    assert config.js_runtime == ""
    assert config.cookies_file == ""
    assert config.proxy == ""
    assert config.socket_timeout == 20
    assert config.concurrent_fragments == 4
    assert config.enrich_metadata is False
    assert config.enrich_timeout == 5
    assert config.write_lrc_sidecar is False
    assert config.link_conversion is True
    assert config.link_match_threshold == 0.75
    assert config.link_candidate_limit == 5
    assert config.link_pick_margin == 0.10


def test_music_downloader_config_registered_on_singleton() -> None:
    assert isinstance(nameless_config.music_downloader, NamelessMusicDownloaderConfig)


def test_music_downloader_config_accepts_partial_override() -> None:
    config = NamelessMusicDownloaderConfig(audio_format="flac", link_match_threshold=0.9)

    assert config.audio_format == "flac"
    assert config.link_match_threshold == 0.9
    assert config.max_playlist_items == 100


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
        assert cfg.api_key == "test-chatbot-key"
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
