from __future__ import annotations

import logging
from typing import cast

import pytest
from nameless.command.music_downloader.metadata.jsonutil import as_mapping
from nameless.command.music_downloader.ytdlp import options as options_module
from nameless.command.music_downloader.ytdlp.options import (
    AUDIO_FORMATS,
    build_download_options,
    build_extract_options,
)
from nameless.config import (
    NamelessDownloaderLimitsConfig,
    NamelessDownloaderNetworkConfig,
    NamelessMusicDownloaderConfig,
)

_LOGGER = logging.getLogger("test-ytdlp-options")
_FORBIDDEN_KEYS = ("verbose", "ignoreerrors", "overwrites", "allowed_extractors", "cookiesfrombrowser")


def _which_none(_name: str) -> None:
    """Stand-in for shutil.which that finds no runtime."""
    return None


@pytest.fixture(autouse=True)
def _no_js_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    # keep option building deterministic: no runtime found unless a test says so
    monkeypatch.setattr(options_module.shutil, "which", _which_none)


def _build(config: NamelessMusicDownloaderConfig | None = None) -> dict[str, object]:
    return build_download_options(
        config or NamelessMusicDownloaderConfig(),
        "%(title)s.%(ext)s",
        progress_hook=lambda _payload: None,
        postprocessor_hook=lambda _payload: None,
        logger=_LOGGER,
    )


def test_download_options_include_required_keys() -> None:
    options = _build()

    for key in (
        "format",
        "outtmpl",
        "noplaylist",
        "playlistend",
        "windowsfilenames",
        "trim_file_name",
        "restrictfilenames",
        "quiet",
        "no_warnings",
        "noprogress",
        "logger",
        "progress_hooks",
        "postprocessor_hooks",
        "postprocessors",
        "socket_timeout",
        "concurrent_fragment_downloads",
    ):
        assert key in options, key


def test_download_options_omit_forbidden_keys() -> None:
    options = _build()

    for key in _FORBIDDEN_KEYS:
        assert key not in options, key


def test_download_options_omit_optional_keys_when_unconfigured() -> None:
    options = _build()

    assert "cookiefile" not in options
    assert "proxy" not in options
    assert "js_runtimes" not in options


def test_download_options_include_configured_optional_keys() -> None:
    config = NamelessMusicDownloaderConfig(
        network=NamelessDownloaderNetworkConfig(
            cookies_file=" ~/cookies.txt ",
            proxy="http://127.0.0.1:8080",
            js_runtime="Node",
        )
    )

    options = _build(config)

    assert str(options["cookiefile"]).endswith("cookies.txt")
    assert "~" not in str(options["cookiefile"])
    assert options["proxy"] == "http://127.0.0.1:8080"
    assert options["js_runtimes"] == {"node": {}}


@pytest.mark.parametrize("audio_format", sorted(AUDIO_FORMATS))
def test_download_options_map_audio_format(audio_format: str) -> None:
    options = _build(NamelessMusicDownloaderConfig(audio_format=audio_format))
    raw_postprocessors: object = options["postprocessors"]
    assert isinstance(raw_postprocessors, list), "postprocessors must be a list"

    items = cast("list[object]", raw_postprocessors)
    entries = [entry for entry in (as_mapping(item) for item in items) if entry is not None]
    extract = next(entry for entry in entries if entry["key"] == "FFmpegExtractAudio")
    assert extract["preferredcodec"] == audio_format


def test_download_options_reject_unknown_audio_format() -> None:
    with pytest.raises(ValueError, match="unsupported audio format"):
        _build(NamelessMusicDownloaderConfig(audio_format="wav"))


def test_download_options_clamp_numeric_limits() -> None:
    options = _build(
        NamelessMusicDownloaderConfig(
            limits=NamelessDownloaderLimitsConfig(max_playlist_items=0),
            network=NamelessDownloaderNetworkConfig(concurrent_fragments=0),
        )
    )

    assert options["playlistend"] == 1
    assert options["concurrent_fragment_downloads"] == 1


def test_extract_options_are_flat_and_playlist_aware() -> None:
    options = build_extract_options(
        NamelessMusicDownloaderConfig(
            limits=NamelessDownloaderLimitsConfig(max_playlist_items=10),
        ),
        flat=True,
        noplaylist=False,
        logger=_LOGGER,
        playlist_limit=10,
    )

    assert options["extract_flat"] is True
    assert options["noplaylist"] is False
    assert options["playlistend"] == 10


def test_extract_options_omit_playlist_limit_when_not_given() -> None:
    options = build_extract_options(
        NamelessMusicDownloaderConfig(),
        flat=True,
        noplaylist=True,
        logger=_LOGGER,
    )

    assert "playlistend" not in options


def test_js_runtime_autodetects_first_available(monkeypatch: pytest.MonkeyPatch) -> None:
    def _which_node(name: str) -> str | None:
        return "/usr/bin/node" if name == "node" else None

    monkeypatch.setattr(options_module.shutil, "which", _which_node)

    options = _build(NamelessMusicDownloaderConfig(network=NamelessDownloaderNetworkConfig(js_runtime="")))

    assert options["js_runtimes"] == {"node": {}}


def test_js_runtime_autodetect_prefers_deno(monkeypatch: pytest.MonkeyPatch) -> None:
    def _which_any(name: str) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr(options_module.shutil, "which", _which_any)

    options = _build(NamelessMusicDownloaderConfig(network=NamelessDownloaderNetworkConfig(js_runtime="")))

    assert options["js_runtimes"] == {"deno": {}}


def test_js_runtime_autodetect_omits_when_none_available() -> None:
    options = _build(NamelessMusicDownloaderConfig(network=NamelessDownloaderNetworkConfig(js_runtime="")))

    assert "js_runtimes" not in options


def test_js_runtime_rejects_unknown_runtime() -> None:
    with pytest.raises(ValueError, match="unsupported js runtime"):
        _build(NamelessMusicDownloaderConfig(network=NamelessDownloaderNetworkConfig(js_runtime="quickjs")))
