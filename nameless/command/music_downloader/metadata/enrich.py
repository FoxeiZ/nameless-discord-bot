from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Protocol

from nameless.command.music_downloader.exceptions import DownloadCommandError
from nameless.command.music_downloader.metadata.innertube import find_album_browse_id
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence
from nameless.command.music_downloader.metadata.models import AlbumInfo, MetadataProvider

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from nameless.command.music_downloader.metadata.matcher import TrackMatcher
    from nameless.command.music_downloader.models import TrackMetadata
    from nameless.command.music_downloader.ytdlp.options import FlatMode

__all__ = ["AlbumInfo", "apply_enrichment", "enrich_from_providers", "resolve_album"]

logger = logging.getLogger("MusicDownloaderMetadata")

_DEFAULT_PLAYLIST_LIMIT = 500


class AlbumLookup(Protocol):
    """Minimal slice of `InnerTubeClient` needed to resolve an album."""

    async def fetch_next(self, video_id: str) -> dict[str, object] | None: ...

    async def fetch_browse(self, browse_id: str) -> dict[str, object] | None: ...


class TrackListExtractor(Protocol):
    """Minimal slice of `YtDlpClient` used to resolve album track order."""

    async def extract(
        self,
        url: str,
        *,
        flat: FlatMode,
        noplaylist: bool,
        playlist_limit: int | None = None,
    ) -> dict[str, Any]: ...


def _dig(value: object, *path: str | int) -> object:
    current = value
    for step in path:
        if isinstance(step, int):
            items = as_sequence(current)
            if step >= len(items) or step < -len(items):
                return None
            current = items[step]
        else:
            mapping = as_mapping(current)
            if mapping is None:
                return None
            current = mapping.get(step)
    return current


def _first_renderer(value: object, key: str) -> object | None:
    for item in as_sequence(value):
        mapping = as_mapping(item)
        if mapping is not None and key in mapping:
            return mapping[key]
    return None


def _run_text(container: object, index: int) -> str:
    runs = as_sequence(_dig(container, "runs"))
    if not runs:
        return ""
    run = as_mapping(runs[index])
    text = run.get("text") if run is not None else None
    return text if isinstance(text, str) else ""


def _parse_album_header(browse: Mapping[str, object]) -> tuple[str, str, str] | None:
    tabs = as_sequence(_dig(browse, "contents", "twoColumnBrowseResultsRenderer", "tabs"))
    if not tabs:
        return None
    section_contents = _dig(tabs[0], "tabRenderer", "content", "sectionListRenderer", "contents")
    header = _first_renderer(section_contents, "musicResponsiveHeaderRenderer")
    if header is None:
        return None

    album = _run_text(_dig(header, "title"), 0)
    if not album:
        return None
    album_artist = _run_text(_dig(header, "straplineTextOne"), 0)
    subtitle_runs = as_sequence(_dig(header, "subtitle", "runs"))
    release_year = _run_text(_dig(header, "subtitle"), len(subtitle_runs) - 1) if subtitle_runs else ""
    return album, album_artist, release_year


def album_track_ids(entries: object) -> list[str]:
    track_ids: list[str] = []
    for entry in as_sequence(entries):
        mapping = as_mapping(entry)
        video_id = mapping.get("id") if mapping is not None else None
        if isinstance(video_id, str) and video_id:
            track_ids.append(video_id)
    return track_ids


async def _fetch_track_ids(album_id: str, extractor: TrackListExtractor, playlist_limit: int) -> list[str]:
    try:
        info = await extractor.extract(
            f"https://music.youtube.com/browse/{album_id}",
            flat="in_playlist",
            noplaylist=False,
            playlist_limit=playlist_limit,
        )
    except DownloadCommandError as exc:
        logger.debug("album track list unavailable for %s: %s", album_id, exc)
        return []
    return album_track_ids(info.get("entries"))


async def _resolve_album(
    video_id: str,
    *,
    client: AlbumLookup,
    extractor: TrackListExtractor | None,
    track_ids: Sequence[str] | None,
    playlist_limit: int,
) -> AlbumInfo | None:
    next_payload = await client.fetch_next(video_id)
    if next_payload is None:
        return None

    album_id = find_album_browse_id(next_payload)
    if album_id is None:
        logger.debug("no album browse id for %s", video_id)
        return None

    browse = await client.fetch_browse(album_id)
    if browse is None:
        return None

    parsed = _parse_album_header(browse)
    if parsed is None:
        return None
    album, album_artist, release_year = parsed

    # InnerTube album shelves use the album-audio ids, which differ from the
    # music-video id, so the order has to come from the yt-dlp playlist view
    ordered_ids = list(track_ids) if track_ids is not None else []
    if not ordered_ids and extractor is not None:
        ordered_ids = await _fetch_track_ids(album_id, extractor, playlist_limit)

    track_number = ""
    if video_id in ordered_ids:
        track_number = f"{ordered_ids.index(video_id) + 1:02d}"

    return AlbumInfo(
        album=album,
        album_artist=album_artist,
        release_year=release_year,
        track_number=track_number,
    )


async def resolve_album(
    video_id: str,
    *,
    client: AlbumLookup,
    extractor: TrackListExtractor | None = None,
    track_ids: Sequence[str] | None = None,
    timeout: float | None = None,
    playlist_limit: int = _DEFAULT_PLAYLIST_LIMIT,
) -> AlbumInfo | None:
    """Resolve YouTube Music album data for a video, or `None`.

    This is best-effort: ordinary YouTube uploads have no album entity, the
    endpoint is undocumented, and any failure must leave tier 1 metadata
    untouched.
    """

    try:
        async with asyncio.timeout(timeout):
            return await _resolve_album(
                video_id,
                client=client,
                extractor=extractor,
                track_ids=track_ids,
                playlist_limit=playlist_limit,
            )
    except TimeoutError:
        logger.debug("album enrichment timed out for %s", video_id)
        return None
    except Exception as exc:
        # metadata must never fail a download
        logger.debug("album enrichment failed for %s: %s", video_id, exc, exc_info=exc)
        return None


def _parse_track_number(value: str) -> int | None:
    if not value:
        return None
    head = value.split("/", 1)[0].strip()
    try:
        number = int(head)
    except ValueError:
        return None
    return number if number > 0 else None


def apply_enrichment(metadata: TrackMetadata, enriched: AlbumInfo) -> None:
    """Merge catalog data into track metadata without overwriting known values."""

    if enriched.album and not metadata.get("album"):
        metadata["album"] = enriched.album
    if enriched.album_artist and not metadata.get("album_artist"):
        metadata["album_artist"] = enriched.album_artist
    if enriched.release_year and not metadata.get("release_date"):
        metadata["release_date"] = enriched.release_year
    if enriched.isrc and not metadata.get("isrc"):
        metadata["isrc"] = enriched.isrc
    if enriched.genre and not metadata.get("genre"):
        metadata["genre"] = enriched.genre

    track_number = _parse_track_number(enriched.track_number)
    if track_number is not None and not metadata.get("track_number"):
        metadata["track_number"] = track_number


def _has_data(info: AlbumInfo) -> bool:
    return bool(info.album or info.album_artist or info.release_year or info.track_number or info.genre or info.isrc)


def _merge(base: AlbumInfo, extra: AlbumInfo) -> AlbumInfo:
    return AlbumInfo(
        album=base.album or extra.album,
        album_artist=base.album_artist or extra.album_artist,
        release_year=base.release_year or extra.release_year,
        track_number=base.track_number or extra.track_number,
        genre=base.genre or extra.genre,
        isrc=base.isrc or extra.isrc,
    )


async def _safe_lookup(
    provider: MetadataProvider,
    *,
    title: str,
    artist: str,
    duration: float | None,
    matcher: TrackMatcher,
) -> AlbumInfo | None:
    try:
        return await provider.lookup(title=title, artist=artist, duration=duration, matcher=matcher)
    except Exception as exc:
        # a provider must never fail the download
        logger.debug("metadata provider %s failed: %s", type(provider).__name__, exc, exc_info=exc)
        return None


async def enrich_from_providers(
    metadata: TrackMetadata,
    *,
    enabled: bool,
    providers: Sequence[MetadataProvider],
    matcher: TrackMatcher,
    timeout: float | None = None,
) -> AlbumInfo | None:
    """Query the opt-in providers and merge whatever they confidently return.

    Returns `None` without any network call when enrichment is disabled or the
    track has no title to search for.
    """

    if not enabled:
        return None

    title = metadata.get("title") or ""
    if not title:
        return None
    artist = metadata.get("artists") or ""
    duration_ms = metadata.get("duration_ms") or 0
    duration = duration_ms / 1000.0 if duration_ms > 0 else None

    merged = AlbumInfo()
    try:
        async with asyncio.timeout(timeout):
            for provider in providers:
                result = await _safe_lookup(
                    provider,
                    title=title,
                    artist=artist,
                    duration=duration,
                    matcher=matcher,
                )
                if result is not None and _has_data(result):
                    merged = _merge(merged, result)
    except TimeoutError:
        logger.debug("third-party metadata enrichment timed out for %r", title)

    return merged if _has_data(merged) else None
