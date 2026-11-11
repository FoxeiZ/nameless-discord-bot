from __future__ import annotations

from nameless.config import NamelessMusicDownloaderConfig, nameless_config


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
