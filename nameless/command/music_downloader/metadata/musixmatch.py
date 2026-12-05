from __future__ import annotations

import logging
from collections import OrderedDict
from typing import TYPE_CHECKING, Final, cast

import httpx

from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence
from nameless.command.music_downloader.metadata.matcher import clean_album_name
from nameless.command.music_downloader.metadata.models import AlbumInfo

if TYPE_CHECKING:
    from nameless.command.music_downloader.metadata.matcher import TrackMatcher

__all__ = ["MusixMatchMetadata"]

logger = logging.getLogger("MusicDownloaderMetadata")

_TOKEN_ENDPOINT: Final[str] = "https://apic-desktop.musixmatch.com/ws/1.1/token.get"  # noqa: S105 - endpoint, not a secret
_LOOKUP_URL: Final[str] = "https://apic-desktop.musixmatch.com/ws/1.1/macro.subtitles.get"
_APP_ID: Final[str] = "web-desktop-app-v1.0"
_DEFAULT_CACHE_SIZE: Final[int] = 128
_MATCH_THRESHOLD: Final[float] = 0.75
_HEADERS: Final[dict[str, str]] = {
    "authority": "apic-desktop.musixmatch.com",
    "cookie": "mxm_bab=AB",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
    ),
}


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _year(value: str) -> str:
    if len(value) < 4:
        return ""
    head = value[:4]
    return head if head.isdigit() else ""


def _genre(value: object) -> str:
    body = as_mapping(value)
    if body is None:
        return ""
    for item in as_sequence(body.get("music_genre_list")):
        entry = as_mapping(item)
        genre = as_mapping(entry.get("music_genre")) if entry is not None else None
        name = _text(genre.get("music_genre_name")) if genre is not None else ""
        if name:
            return name
    return ""


def _track_number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return ""
    return f"{value:02d}"


class MusixMatchMetadata:
    """MuseMatch metadata lookups behind the same matcher as every other source.

    The public desktop token is heavily rate limited and has been observed
    returning the same unrelated track for every query, so a result is only
    used when `TrackMatcher` accepts it.
    """

    def __init__(self, session: httpx.AsyncClient, *, cache_size: int = _DEFAULT_CACHE_SIZE) -> None:
        self._session = session
        self._cache_size = max(0, cache_size)
        self._cache: OrderedDict[str, AlbumInfo] = OrderedDict()
        self._token: str | None = None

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

        track = await self._fetch_track(title, artist)
        if track is None:
            return None

        candidate_title = _text(track.get("track_name"))
        candidate_artist = _text(track.get("artist_name"))
        if not candidate_title or not candidate_artist:
            return None

        score = matcher.evaluate_candidate(
            title,
            artist,
            duration,
            candidate_title,
            candidate_artist,
            _seconds(track.get("track_length")),
            threshold=_MATCH_THRESHOLD,
        )
        if not score.passed:
            logger.debug("MusixMatch candidate rejected for %r by %s", title, artist)
            return None

        result = AlbumInfo(
            album=clean_album_name(_text(track.get("album_name"))),
            album_artist=candidate_artist,
            release_year=_year(_text(track.get("first_release_date"))),
            track_number=_track_number(track.get("track_number")),
            genre=_genre(track.get("primary_genres")),
            isrc=_text(track.get("track_isrc")),
        )
        if self._cache_size:
            self._cache[key] = result
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return result

    async def _fetch_track(self, title: str, artist: str) -> dict[str, object] | None:
        for renew in (False, True):
            token = await self._get_token(force_refresh=renew)
            if token is None:
                return None

            payload = await self._request_track(token, title, artist)
            if payload is None:
                return None

            message = as_mapping(payload.get("message"))
            header = as_mapping(message.get("header")) if message is not None else None
            status = header.get("status_code") if header is not None else None
            if status == 200:
                return self._extract_track(message)

            if renew or (status != 401 and (header.get("hint") if header is not None else None) != "renew"):
                logger.debug("MusixMatch lookup failed with status %s", status)
                return None

            # token expired, drop it and retry once
            self._token = None

        return None

    async def _request_track(self, token: str, title: str, artist: str) -> dict[str, object] | None:
        params = {
            "q_track": title,
            "q_artist": artist,
            "usertoken": token,
            "app_id": _APP_ID,
            "format": "json",
            "namespace": "lyrics_richsynched",
            "subtitle_format": "mxm",
        }
        try:
            response = await self._session.get(_LOOKUP_URL, params=params, headers=_HEADERS)
            response.raise_for_status()
            payload = cast("object", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("MusixMatch lookup failed: %s", exc)
            return None
        return as_mapping(payload)

    @staticmethod
    def _extract_track(message: dict[str, object] | None) -> dict[str, object] | None:
        body = as_mapping(message.get("body")) if message is not None else None
        calls = as_mapping(body.get("macro_calls")) if body is not None else None
        matcher_call = as_mapping(calls.get("matcher.track.get")) if calls is not None else None
        matcher_message = as_mapping(matcher_call.get("message")) if matcher_call is not None else None
        if matcher_message is None:
            return None

        header = as_mapping(matcher_message.get("header"))
        if header is None or header.get("status_code") != 200:
            return None
        matcher_body = as_mapping(matcher_message.get("body"))
        return as_mapping(matcher_body.get("track")) if matcher_body is not None else None

    async def _get_token(self, *, force_refresh: bool = False) -> str | None:
        if self._token is not None and not force_refresh:
            return self._token

        try:
            response = await self._session.get(
                _TOKEN_ENDPOINT,
                params={"app_id": _APP_ID},
                headers=_HEADERS,
            )
            response.raise_for_status()
            payload = cast("object", response.json())
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("MusixMatch token request failed: %s", exc)
            return None

        mapping = as_mapping(payload)
        message = as_mapping(mapping.get("message")) if mapping is not None else None
        header = as_mapping(message.get("header")) if message is not None else None
        body = as_mapping(message.get("body")) if message is not None else None
        if header is None or header.get("status_code") != 200 or body is None:
            logger.debug("MusixMatch token request returned an error")
            return None

        token = _text(body.get("user_token"))
        self._token = token or None
        return self._token
