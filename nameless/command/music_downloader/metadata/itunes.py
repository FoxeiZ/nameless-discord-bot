from __future__ import annotations

import logging
from collections import OrderedDict
from typing import TYPE_CHECKING, Final, cast

import httpx

from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence
from nameless.command.music_downloader.metadata.models import AlbumInfo

if TYPE_CHECKING:
    from nameless.command.music_downloader.metadata.matcher import TrackMatcher

__all__ = ["ITunesMetadata"]

logger = logging.getLogger("MusicDownloaderMetadata")

_SEARCH_URL: Final[str] = "https://itunes.apple.com/search"
_DEFAULT_LIMIT: Final[int] = 10
_DEFAULT_CACHE_SIZE: Final[int] = 128
_MATCH_THRESHOLD: Final[float] = 0.75


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _millis_to_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value) / 1000.0


def _year(value: object) -> str:
    if not isinstance(value, str) or len(value) < 4:
        return ""
    head = value[:4]
    return head if head.isdigit() else ""


def _track_number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return ""
    return f"{value:02d}"


class ITunesMetadata:
    """Unauthenticated iTunes Search API lookups.

    Results are scored with `TrackMatcher`, so a search that returns unrelated
    songs (common for short or non-Latin queries) yields `None` rather than
    wrong tags.
    """

    def __init__(
        self,
        session: httpx.AsyncClient,
        *,
        cache_size: int = _DEFAULT_CACHE_SIZE,
        limit: int = _DEFAULT_LIMIT,
    ) -> None:
        self._session = session
        self._cache_size = max(0, cache_size)
        self._limit = max(1, limit)
        self._cache: OrderedDict[str, AlbumInfo] = OrderedDict()

    async def lookup(
        self,
        *,
        title: str,
        artist: str,
        duration: float | None,
        matcher: TrackMatcher,
    ) -> AlbumInfo | None:
        key = f"{title.casefold()}|{artist.casefold()}"
        if self._cache_size:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached

        result = await self._lookup_uncached(title=title, artist=artist, duration=duration, matcher=matcher)
        if result is not None and self._cache_size:
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return result

    async def _lookup_uncached(
        self,
        *,
        title: str,
        artist: str,
        duration: float | None,
        matcher: TrackMatcher,
    ) -> AlbumInfo | None:
        term = " ".join(part for part in (artist, title) if part).strip()
        if not term:
            return None

        try:
            response = await self._session.get(
                _SEARCH_URL,
                params={"term": term, "entity": "song", "limit": self._limit},
            )
            response.raise_for_status()
            payload = cast("object", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("iTunes lookup failed: %s", exc)
            return None

        body = as_mapping(payload)
        if body is None:
            return None

        best_score = 0.0
        best: AlbumInfo | None = None
        for item in as_sequence(body.get("results")):
            entry = as_mapping(item)
            if entry is None:
                continue
            candidate_title = _text(entry.get("trackName"))
            candidate_artist = _text(entry.get("artistName"))
            if not candidate_title or not candidate_artist:
                continue

            score = matcher.evaluate_candidate(
                title,
                artist,
                duration,
                candidate_title,
                candidate_artist,
                _millis_to_seconds(entry.get("trackTimeMillis")),
                threshold=_MATCH_THRESHOLD,
            )
            if not score.passed or score.score <= best_score:
                continue

            best_score = score.score
            best = AlbumInfo(
                album=_text(entry.get("collectionName")),
                album_artist=candidate_artist,
                release_year=_year(entry.get("releaseDate")),
                track_number=_track_number(entry.get("trackNumber")),
                genre=_text(entry.get("primaryGenreName")),
            )

        return best
