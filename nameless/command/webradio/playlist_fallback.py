from __future__ import annotations

import asyncio
import logging
import random
import urllib.parse
from typing import TYPE_CHECKING

import pomice

from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.command.music_downloader.ytdlp.search import resolve

if TYPE_CHECKING:
    from collections.abc import Sequence

    from nameless.command.music.player import CustomPlayer
    from nameless.config import NamelessMusicDownloaderConfig

logger = logging.getLogger("nameless.webradio.playlist_fallback")


def is_youtube_playlist_url(raw_url: str) -> bool:
    parsed = urllib.parse.urlsplit(raw_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.strip("[]").lower().rstrip(".")
    if host not in {"youtube.com", "youtu.be"} and not host.endswith(".youtube.com"):
        return False
    params = urllib.parse.parse_qs(parsed.query)
    return bool(params.get("list"))


def _unwrap_results(results: list[pomice.Track] | pomice.Playlist | None) -> list[pomice.Track]:
    if isinstance(results, pomice.Playlist):
        return list(results.tracks)
    return list(results) if results else []


async def extract_youtube_playlist_urls(
    url: str,
    *,
    config: NamelessMusicDownloaderConfig,
    max_items: int = 500,
) -> list[str]:
    client = YtDlpClient(config)
    collection = await resolve(client, url.strip(), max_items=max(1, max_items))
    urls: list[str] = []
    seen: set[str] = set()
    for item in collection.tracks:
        target = f"https://www.youtube.com/watch?v={item.video_id}" if item.video_id else item.webpage_url.strip()
        if target and target not in seen:
            seen.add(target)
            urls.append(target)
    return urls


async def resolve_urls_to_pomice_tracks(
    player: CustomPlayer,
    urls: Sequence[str],
    *,
    concurrency: int = 3,
) -> list[pomice.Track]:
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def _load_one(track_url: str) -> pomice.Track | None:
        async with semaphore:
            try:
                loaded = _unwrap_results(await player.get_tracks(track_url))
            except Exception as exc:
                logger.debug("Skipping unresolvable playlist entry %r: %s", track_url, exc)
                return None
            return loaded[0] if loaded else None

    resolved_items = await asyncio.gather(*(_load_one(item) for item in urls))
    return [item for item in resolved_items if item is not None]


async def load_tracks_with_playlist_fallback(
    player: CustomPlayer,
    query: str,
    *,
    config: NamelessMusicDownloaderConfig,
    batch_limit: int = 25,
    max_extract: int = 500,
    shuffle_fallback: bool = False,
) -> tuple[list[pomice.Track], list[str]]:
    first_error: Exception | None = None
    try:
        tracks = _unwrap_results(await player.get_tracks(query))
    except Exception as exc:
        tracks = []
        first_error = exc

    if tracks:
        if shuffle_fallback:
            random.shuffle(tracks)
        return tracks, []

    if not is_youtube_playlist_url(query):
        if first_error is not None:
            raise first_error
        return [], []

    urls = await extract_youtube_playlist_urls(query, config=config, max_items=max_extract)
    if shuffle_fallback:
        random.shuffle(urls)

    initial_urls = urls[: max(1, batch_limit)]
    remaining_urls = urls[max(1, batch_limit) :]
    resolved = await resolve_urls_to_pomice_tracks(player, initial_urls)
    if not resolved and first_error is not None:
        raise first_error
    return resolved, remaining_urls
