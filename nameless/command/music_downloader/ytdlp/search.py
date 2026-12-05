from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from nameless.command.music_downloader.exceptions import NoTracksFoundError
from nameless.command.music_downloader.ytdlp.models import YtDlpTrack

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nameless.command.music_downloader.ytdlp.client import YtDlpClient

__all__ = ["ResolvedCollection", "resolve", "search"]


@dataclass(eq=False, repr=False, slots=True)
class ResolvedCollection:
    title: str
    tracks: list[YtDlpTrack]
    is_playlist: bool


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _entries(info: Mapping[str, object], limit: int) -> list[Mapping[str, object]]:
    raw = info.get("entries")
    if not isinstance(raw, list):
        return [info]

    entries: list[Mapping[str, object]] = []
    for entry in cast("list[object]", raw):
        if isinstance(entry, dict):
            entries.append(cast("Mapping[str, object]", entry))
        if len(entries) >= limit:
            break
    return entries


def _to_tracks(info: Mapping[str, object], limit: int) -> list[YtDlpTrack]:
    tracks = [YtDlpTrack.from_extraction(entry) for entry in _entries(info, limit)]
    # a flat playlist can contain null entries for unavailable tracks
    return [track for track in tracks if track.video_id or track.webpage_url]


async def search(client: YtDlpClient, query: str, limit: int) -> list[YtDlpTrack]:
    """Search YouTube for `query` and return the ranked candidates."""

    normalized = query.strip()
    if not normalized:
        raise NoTracksFoundError(NoTracksFoundError.default_message)

    info = await client.extract(f"ytsearch{max(1, limit)}:{normalized}", flat=True, noplaylist=True)
    tracks = _to_tracks(info, max(1, limit))
    if not tracks:
        raise NoTracksFoundError(NoTracksFoundError.default_message)
    return tracks


async def resolve(client: YtDlpClient, url: str, *, max_items: int) -> ResolvedCollection:
    """Probe a URL and return either a single track or a capped playlist."""

    info = await client.extract(url, flat=True, noplaylist=False, playlist_limit=max_items)
    tracks = _to_tracks(info, max_items)
    if not tracks:
        raise NoTracksFoundError(NoTracksFoundError.default_message)

    return ResolvedCollection(
        title=_text(info.get("title")) or url,
        tracks=tracks,
        is_playlist=info.get("_type") == "playlist",
    )
