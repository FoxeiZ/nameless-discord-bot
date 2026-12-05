from __future__ import annotations

import logging
from typing import Final

from nameless.command.music_downloader.exceptions import (
    AuthRequiredError,
    DownloadCommandError,
    TrackPrivateError,
    TrackUnavailableError,
    UnsupportedUrlError,
)

__all__ = ["translate_download_error"]

logger = logging.getLogger("MusicDownloaderYtDlp")

_UNSUPPORTED_HINTS: Final[tuple[str, ...]] = (
    "unsupported url",
    "no supporting handlers",
    "no suitable request handler",
    "no suitable extractor",
)
_PRIVATE_HINTS: Final[tuple[str, ...]] = (
    "private video",
    "this video is private",
    "video is private",
)
_AUTH_HINTS: Final[tuple[str, ...]] = (
    "sign in to confirm",
    "confirm your age",
    "age verification",
    "age-restricted",
    "age restricted",
    "login required",
    "use --cookies",
)
_NOT_FOUND_HINTS: Final[tuple[str, ...]] = (
    "http error 404",
    "404 not found",
)
_UNAVAILABLE_HINTS: Final[tuple[str, ...]] = (
    "video unavailable",
    "video is unavailable",
    "no longer available",
    "removed by the uploader",
    "this video has been removed",
)

NOT_FOUND_MESSAGE: Final[str] = "That link returned 404."


def _contains_any(text: str, hints: tuple[str, ...]) -> bool:
    return any(hint in text for hint in hints)


def translate_download_error(exc: Exception) -> DownloadCommandError:
    """Map a yt-dlp failure onto the user facing exception vocabulary."""

    text = str(exc).casefold()

    if _contains_any(text, _PRIVATE_HINTS):
        return TrackPrivateError(TrackPrivateError.default_message)
    if _contains_any(text, _AUTH_HINTS):
        return AuthRequiredError(AuthRequiredError.default_message)
    if _contains_any(text, _UNSUPPORTED_HINTS):
        return UnsupportedUrlError(UnsupportedUrlError.default_message)
    if _contains_any(text, _NOT_FOUND_HINTS):
        return TrackUnavailableError(NOT_FOUND_MESSAGE)
    if _contains_any(text, _UNAVAILABLE_HINTS):
        return TrackUnavailableError(TrackUnavailableError.default_message)

    logger.error("unhandled yt-dlp failure: %s", exc, exc_info=exc)
    return DownloadCommandError(DownloadCommandError.default_message)
