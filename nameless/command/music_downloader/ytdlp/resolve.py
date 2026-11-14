from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nameless.command.music_downloader.exceptions import DownloadCommandError
from nameless.command.music_downloader.ytdlp.search import search

if TYPE_CHECKING:
    from pathlib import Path

    from nameless.command.music_downloader.models import TrackMetadata
    from nameless.command.music_downloader.ytdlp.client import YtDlpClient
    from nameless.config import NamelessMusicDownloaderConfig

__all__ = ["search_tracks", "validate_duration", "validate_file_size"]

logger = logging.getLogger("MusicDownloaderResolution")


def validate_duration(track: TrackMetadata, max_duration_seconds: int) -> None:
    """Reject a track that exceeds the configured duration limit."""
    if max_duration_seconds <= 0:
        return

    duration_ms = track.get("duration_ms") or 0
    if duration_ms <= 0:
        return

    if duration_ms > max_duration_seconds * 1000:
        minutes = duration_ms // 60000
        raise DownloadCommandError(
            f"Track '{track['title']}' is {minutes} minutes long, "
            f"which exceeds the {max_duration_seconds // 60} minute limit."
        )


async def validate_file_size(path: Path, max_file_size_mb: int) -> None:
    """Reject a downloaded file that exceeds the configured size limit."""
    if max_file_size_mb <= 0:
        return

    size_bytes = await asyncio.to_thread(lambda: path.stat().st_size)
    size_mb = size_bytes / (1024 * 1024)
    if size_mb > max_file_size_mb:
        raise DownloadCommandError(f"Downloaded file is {size_mb:.1f}MB, which exceeds the {max_file_size_mb}MB limit.")


async def search_tracks(
    client: YtDlpClient,
    query: str,
    config: NamelessMusicDownloaderConfig,
) -> list[TrackMetadata]:
    """Search YouTube for a text query and return normalized track metadata."""
    normalized = query.strip()
    if not normalized:
        raise DownloadCommandError("Search query is empty.")

    candidates = await search(client, normalized, max(1, config.links.link_candidate_limit))
    logger.debug("Search for %r returned %d candidate(s)", normalized, len(candidates))
    return [candidate.to_track_metadata() for candidate in candidates]
