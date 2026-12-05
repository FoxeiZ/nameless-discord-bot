from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

import httpx

from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["DeezerResolver", "search_deezer"]

logger = logging.getLogger("MusicDownloaderLinks")

_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:/[a-z]{2})?/(?P<kind>track|album)/(?P<id>\d+)",
    re.IGNORECASE,
)
_API_BASE: Final[str] = "https://api.deezer.com"
_HEADERS: Final[dict[str, str]] = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
}


class DeezerResolver:
    """Extract metadata from Deezer links via unauthenticated REST API."""

    async def resolve(self, url: str, session: httpx.AsyncClient | None = None) -> ResolvedLink | None:
        """Resolve a Deezer track or album URL into normalized metadata."""

        owns_session = session is None
        client = session or httpx.AsyncClient(timeout=10.0, follow_redirects=True)
        try:
            target_url = await self._follow_shortener_if_needed(client, url)
            match = _PATH_PATTERN.search(urlparse(target_url).path)
            if not match:
                return None

            kind = match.group("kind").lower()
            entity_id = match.group("id")

            if kind == "track":
                return await self._resolve_track(client, entity_id)
            if kind == "album":
                return await self._resolve_album(client, entity_id)
            return None
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Failed to resolve Deezer URL %s: %s", url, exc)
            return None
        finally:
            if owns_session:
                await client.aclose()

    @staticmethod
    async def _follow_shortener_if_needed(client: httpx.AsyncClient, url: str) -> str:
        parsed = urlparse(url)
        if "deezer.page.link" in (parsed.hostname or "").lower():
            response = await client.head(url, headers=_HEADERS)
            return str(response.url)
        return url

    @classmethod
    async def _resolve_track(cls, client: httpx.AsyncClient, track_id: str) -> ResolvedLink | None:
        response = await client.get(f"{_API_BASE}/track/{track_id}", headers=_HEADERS)
        if response.status_code != 200:
            return None

        data = as_mapping(response.json())
        if data is None or "error" in data:
            return None

        metadata = cls.parse_track_payload(data)
        if not metadata:
            return None
        return ResolvedLink(tracks=[metadata], is_collection=False)

    @classmethod
    async def _resolve_album(cls, client: httpx.AsyncClient, album_id: str) -> ResolvedLink | None:
        response = await client.get(f"{_API_BASE}/album/{album_id}", headers=_HEADERS)
        if response.status_code != 200:
            return None

        data = as_mapping(response.json())
        if data is None or "error" in data:
            return None

        return cls.parse_album_payload(data)

    @classmethod
    def parse_track_payload(cls, data: Mapping[str, object]) -> LinkMetadata | None:
        """Parse Deezer track JSON payload into LinkMetadata."""

        title = str(data.get("title") or "").strip()
        if not title:
            return None

        artists: list[str] = []
        artist_obj = as_mapping(data.get("artist"))
        if artist_obj is not None:
            artist_name = artist_obj.get("name")
            if isinstance(artist_name, str) and artist_name.strip():
                artists.append(artist_name.strip())

        album_title: str | None = None
        cover_url: str | None = None
        album_obj = as_mapping(data.get("album"))
        if album_obj is not None:
            name = album_obj.get("title")
            if isinstance(name, str) and name.strip():
                album_title = name.strip()
            cover = album_obj.get("cover_xl") or album_obj.get("cover_big")
            if isinstance(cover, str) and cover.strip():
                cover_url = cover.strip()

        duration_sec = data.get("duration")
        duration_ms = int(duration_sec * 1000) if isinstance(duration_sec, (int, float)) else None

        isrc_val = data.get("isrc")
        isrc = str(isrc_val).strip() if isinstance(isrc_val, str) and isrc_val.strip() else None

        release_year: int | None = None
        release_date = data.get("release_date")
        if isinstance(release_date, str) and len(release_date) >= 4 and release_date[:4].isdigit():
            release_year = int(release_date[:4])

        track_position = data.get("track_position")
        track_number = int(track_position) if isinstance(track_position, int) else None

        return LinkMetadata(
            title=title,
            artists=artists,
            album=album_title,
            duration_ms=duration_ms,
            isrc=isrc,
            cover_url=cover_url,
            source="deezer",
            release_year=release_year,
            track_number=track_number,
        )

    @classmethod
    def parse_album_payload(cls, data: Mapping[str, object]) -> ResolvedLink | None:
        """Parse Deezer album JSON payload into ResolvedLink."""

        album_title = str(data.get("title") or "").strip()
        tracks_obj = as_mapping(data.get("tracks"))
        if tracks_obj is None:
            return None

        track_items = as_sequence(tracks_obj.get("data"))
        if not track_items:
            return None

        cover_val = data.get("cover_xl") or data.get("cover_big")
        album_cover = str(cover_val).strip() if isinstance(cover_val, str) else None

        release_year: int | None = None
        release_date = data.get("release_date")
        if isinstance(release_date, str) and len(release_date) >= 4 and release_date[:4].isdigit():
            release_year = int(release_date[:4])

        tracks: list[LinkMetadata] = []
        for index, item in enumerate(track_items, start=1):
            entry = as_mapping(item)
            if entry is None:
                continue
            title = str(entry.get("title") or "").strip()
            if not title:
                continue

            artists: list[str] = []
            artist_obj = as_mapping(entry.get("artist"))
            if artist_obj is not None:
                artist_name = artist_obj.get("name")
                if isinstance(artist_name, str) and artist_name.strip():
                    artists.append(artist_name.strip())

            duration_sec = entry.get("duration")
            duration_ms = int(duration_sec * 1000) if isinstance(duration_sec, (int, float)) else None

            pos_val = entry.get("track_position")
            track_num = int(pos_val) if isinstance(pos_val, int) else index

            tracks.append(
                LinkMetadata(
                    title=title,
                    artists=artists,
                    album=album_title or None,
                    duration_ms=duration_ms,
                    isrc=None,
                    cover_url=album_cover,
                    source="deezer",
                    release_year=release_year,
                    track_number=track_num,
                )
            )

        if not tracks:
            return None

        return ResolvedLink(tracks=tracks, collection_title=album_title or None, is_collection=True)


async def search_deezer(
    query: str,
    limit: int = 5,
    session: httpx.AsyncClient | None = None,
) -> list[LinkMetadata]:
    """Search Deezer for track candidates by text query."""

    clean_query = query.strip()
    if not clean_query:
        return []

    owns_session = session is None
    client = session or httpx.AsyncClient(timeout=10.0)
    try:
        response = await client.get(
            f"{_API_BASE}/search",
            params={"q": clean_query, "limit": max(1, limit)},
            headers=_HEADERS,
        )
        if response.status_code != 200:
            return []

        payload = as_mapping(response.json())
        if payload is None:
            return []

        raw_items = as_sequence(payload.get("data"))

        results: list[LinkMetadata] = []
        for item in raw_items:
            entry = as_mapping(item)
            if entry is not None:
                meta = DeezerResolver.parse_track_payload(entry)
                if meta:
                    results.append(meta)
        return results
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Deezer search query failed for %s: %s", query, exc)
        return []
    finally:
        if owns_session:
            await client.aclose()
