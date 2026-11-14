from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Callable
    from logging import Logger

    from nameless.config import NamelessMusicDownloaderConfig

__all__ = ["AUDIO_FORMATS", "JS_RUNTIMES", "build_download_options", "build_extract_options"]

FlatMode = bool | Literal["in_playlist"]

AUDIO_FORMATS: Final[frozenset[str]] = frozenset({"opus", "m4a", "mp3", "flac"})
JS_RUNTIMES: Final[frozenset[str]] = frozenset({"deno", "node", "bun"})

_FORMAT_SELECTOR: Final[str] = "bestaudio/best"
_MAX_FILE_NAME_LENGTH: Final[int] = 150
_JS_RUNTIME_CANDIDATES: Final[tuple[str, ...]] = ("deno", "node", "bun")


def _resolve_audio_format(audio_format: str) -> str:
    normalized = audio_format.strip().lower()
    if normalized not in AUDIO_FORMATS:
        supported = ", ".join(sorted(AUDIO_FORMATS))
        raise ValueError(f"unsupported audio format {audio_format!r}; expected one of: {supported}")
    return normalized


def _build_postprocessors(codec: str) -> list[dict[str, Any]]:
    # cover art is embedded by the tagger afterwards, so EmbedThumbnail is not used
    # here; it would only write a sidecar image or no-op without writethumbnail.
    return [
        {"key": "FFmpegExtractAudio", "preferredcodec": codec},
        {"key": "FFmpegMetadata", "add_metadata": True},
    ]


def _resolve_js_runtime(js_runtime: str) -> str:
    configured = js_runtime.strip().lower()
    if not configured:
        return next((candidate for candidate in _JS_RUNTIME_CANDIDATES if shutil.which(candidate)), "")
    if configured not in JS_RUNTIMES:
        supported = ", ".join(sorted(JS_RUNTIMES))
        raise ValueError(f"unsupported js runtime {js_runtime!r}; expected one of: {supported}")
    return configured


def _build_common_options(config: NamelessMusicDownloaderConfig, logger: Logger) -> dict[str, Any]:
    options: dict[str, Any] = {
        "windowsfilenames": True,
        "trim_file_name": _MAX_FILE_NAME_LENGTH,
        "restrictfilenames": False,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": logger,
        "socket_timeout": config.network.socket_timeout,
    }

    cookies_file = config.network.cookies_file.strip()
    if cookies_file:
        # yt-dlp expands neither ~ nor $HOME, so resolve it here
        options["cookiefile"] = str(Path(cookies_file).expanduser())

    proxy = config.network.proxy.strip()
    if proxy:
        options["proxy"] = proxy

    js_runtime = _resolve_js_runtime(config.network.js_runtime)
    if js_runtime:
        options["js_runtimes"] = {js_runtime: {}}

    return options


def build_download_options(
    config: NamelessMusicDownloaderConfig,
    output_template: str,
    *,
    progress_hook: Callable[[dict[str, Any]], None],
    postprocessor_hook: Callable[[dict[str, Any]], None],
    logger: Logger,
) -> dict[str, Any]:
    """Build the YoutubeDL options used for a single track download."""

    codec = _resolve_audio_format(config.audio_format)
    options = _build_common_options(config, logger)
    options.update(
        {
            "format": _FORMAT_SELECTOR,
            "outtmpl": output_template,
            "noplaylist": True,
            "playlistend": max(1, config.limits.max_playlist_items),
            "concurrent_fragment_downloads": max(1, config.network.concurrent_fragments),
            "progress_hooks": [progress_hook],
            "postprocessor_hooks": [postprocessor_hook],
            "postprocessors": _build_postprocessors(codec),
        }
    )

    if config.limits.max_file_size_mb > 0:
        # refuse oversized media before it is written to disk
        options["max_filesize"] = config.limits.max_file_size_mb * 1024 * 1024

    if config.limits.max_duration_seconds > 0:
        options["match_filter"] = _max_duration_filter(config.limits.max_duration_seconds)

    return options


def _max_duration_filter(max_duration_seconds: int) -> Callable[[dict[str, Any], Any], str | None]:
    """Build a yt-dlp match filter that rejects overly long media."""

    def _filter(info: dict[str, Any], _incomplete: Any = None) -> str | None:
        duration = info.get("duration")
        if not isinstance(duration, (int, float)):
            return None
        if duration > max_duration_seconds:
            return f"duration exceeds the {max_duration_seconds // 60} minute limit"
        return None

    return _filter


def build_extract_options(
    config: NamelessMusicDownloaderConfig,
    *,
    flat: FlatMode,
    noplaylist: bool,
    logger: Logger,
    playlist_limit: int | None = None,
) -> dict[str, Any]:
    """Build the YoutubeDL options used for a metadata-only probe."""

    options = _build_common_options(config, logger)
    options["extract_flat"] = flat
    options["noplaylist"] = noplaylist
    if playlist_limit is not None:
        options["playlistend"] = max(1, playlist_limit)
    return options
