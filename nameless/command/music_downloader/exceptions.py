from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

from discord.ext import commands

__all__ = [
    "AuthRequiredError",
    "DownloadCommandError",
    "LinkConversionError",
    "NoConfidentMatchError",
    "NoTracksFoundError",
    "TrackPrivateError",
    "TrackUnavailableError",
    "UnsupportedUrlError",
]


class DownloadCommandError(commands.CommandError):
    """Base class for user facing music downloader failures."""

    default_message = "Download failed."


class UnsupportedUrlError(DownloadCommandError):
    default_message = "That link is not supported. Use a YouTube, YouTube Music or SoundCloud link, or a text search."


class TrackUnavailableError(DownloadCommandError):
    default_message = "That video is unavailable."


class TrackPrivateError(DownloadCommandError):
    default_message = "That video is private."


class AuthRequiredError(DownloadCommandError):
    default_message = "That video requires sign-in; configure a cookies file."


class NoTracksFoundError(DownloadCommandError):
    default_message = "No tracks found for that query."


class LinkConversionError(DownloadCommandError):
    default_message = "That link could not be converted to a downloadable track."


class NoConfidentMatchError(LinkConversionError):
    default_message = "No confident match was found for that link."

    def __init__(self, message: str | None = None, *, candidates: Sequence[object] | None = None) -> None:
        super().__init__(message or self.default_message)
        self.candidates: Sequence[object] = candidates or []
