from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import parse_qs, urlparse

import httpx

from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["ItunesResolver", "search_itunes"]

logger = logging.getLogger("MusicDownloaderLinks")

_ALBUM_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"/album/(?:[^/]+/)?(?P<id>\d+)",
    re.IGNORECASE,
)
_SONG_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"/song/(?:[^/]+/)?(?P<id>\d+)",
    re.IGNORECASE,
)
_API_BASE: Final[str] = "https://itunes.apple.com"
_HEADERS: Final[dict[str, str]] = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
}


class ItunesResolver:
    """Extract metadata from Apple Music links via unauthenticated iTunes Search & Lookup API."""

    async def resolve(self, url: str, session: httpx.AsyncClient | None = None) -> ResolvedLink | None:
        """Resolve an Apple Music track or album URL into normalized metadata."""

        owns_session = session is None
        client = session or httpx.AsyncClient(timeout=10.0, follow_redirects=True)
        try:
            parsed = urlparse(url)
            query_params = parse_qs(parsed.query)

            # ?i=track_id points to a specific track within an album URL
            if query_params.get("i"):
                track_id = query_params["i"][0]
                return await self._resolve_track(client, track_id)

            song_match = _SONG_PATH_PATTERN.search(parsed.path)
            if song_match:
                track_id = song_match.group("id")
                return await self._resolve_track(client, track_id)

            album_match = _ALBUM_PATH_PATTERN.search(parsed.path)
            if album_match:
                album_id = album_match.group("id")
                return await self._resolve_album(client, album_id)

            return None
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Failed to resolve Apple Music / iTunes URL %s: %s", url, exc)
            return None
        finally:
            if owns_session:
                await client.aclose()

    @classmethod
    async def _resolve_track(cls, client: httpx.AsyncClient, track_id: str) -> ResolvedLink | None:
        response = await client.get(
            f"{_API_BASE}/lookup",
            params={"id": track_id},
            headers=_HEADERS,
        )
        if response.status_code != 200:
            return None

        payload = as_mapping(response.json())
        if payload is None:
            return None

        results = as_sequence(payload.get("results"))
        if not results:
            return None

        first_track = as_mapping(results[0])
        if first_track is None:
            return None

        metadata = cls.parse_track_payload(first_track)
        if not metadata:
            return None

        return ResolvedLink(tracks=[metadata], is_collection=False)

    @classmethod
    async def _resolve_album(cls, client: httpx.AsyncClient, album_id: str) -> ResolvedLink | None:
        response = await client.get(
            f"{_API_BASE}/lookup",
            params={"id": album_id, "entity": "song"},
            headers=_HEADERS,
        )
        if response.status_code != 200:
            return None

        payload = as_mapping(response.json())
        if payload is None:
            return None

        results = as_sequence(payload.get("results"))
        if not results:
            return None

        collection_title: str | None = None
        tracks: list[LinkMetadata] = []

        for item in results:
            entry = as_mapping(item)
            if entry is None:
                continue
            wrapper = str(entry.get("wrapperType") or "").lower()
            if wrapper == "collection" and collection_title is None:
                collection_name = entry.get("collectionName")
                if isinstance(collection_name, str):
                    collection_title = collection_name.strip()
            elif wrapper == "track":
                meta = cls.parse_track_payload(entry)
                if meta:
                    tracks.append(meta)

        if not tracks:
            return None

        return ResolvedLink(
            tracks=tracks,
            collection_title=collection_title,
            is_collection=True,
        )

    @classmethod
    def parse_track_payload(cls, data: Mapping[str, object]) -> LinkMetadata | None:
        """Parse iTunes track JSON payload into LinkMetadata."""

        title = str(data.get("trackName") or "").strip()
        if not title:
            return None

        artists: list[str] = []
        artist_name = data.get("artistName")
        if isinstance(artist_name, str) and artist_name.strip():
            artists.append(artist_name.strip())

        album: str | None = None
        collection_name = data.get("collectionName")
        if isinstance(collection_name, str) and collection_name.strip():
            album = collection_name.strip()

        duration_val = data.get("trackTimeMillis")
        duration_ms = int(duration_val) if isinstance(duration_val, (int, float)) else None

        track_num_val = data.get("trackNumber")
        track_number = int(track_num_val) if isinstance(track_num_val, int) else None

        release_year: int | None = None
        release_date = data.get("releaseDate")
        if isinstance(release_date, str) and len(release_date) >= 4 and release_date[:4].isdigit():
            release_year = int(release_date[:4])

        cover_url: str | None = None
        art_val = data.get("artworkUrl100") or data.get("artworkUrl60")
        if isinstance(art_val, str) and art_val.strip():
            # upgrade default 100x100 resolution to 600x600 if standard mzstatic pattern
            cover_url = art_val.strip().replace("100x100bb.jpg", "600x600bb.jpg")

        return LinkMetadata(
            title=title,
            artists=artists,
            album=album,
            duration_ms=duration_ms,
            isrc=None,
            cover_url=cover_url,
            source="apple_music",
            release_year=release_year,
            track_number=track_number,
        )


async def search_itunes(
    query: str,
    limit: int = 5,
    session: httpx.AsyncClient | None = None,
) -> list[LinkMetadata]:
    """Search iTunes / Apple Music for track candidates by query."""

    clean_query = query.strip()
    if not clean_query:
        return []

    owns_session = session is None
    client = session or httpx.AsyncClient(timeout=10.0)
    try:
        response = await client.get(
            f"{_API_BASE}/search",
            params={"term": clean_query, "media": "music", "limit": max(1, limit)},
            headers=_HEADERS,
        )
        if response.status_code != 200:
            return []

        payload = as_mapping(response.json())
        if payload is None:
            return []

        results_list = as_sequence(payload.get("results"))

        results: list[LinkMetadata] = []
        for item in results_list:
            entry = as_mapping(item)
            if entry is not None:
                meta = ItunesResolver.parse_track_payload(entry)
                if meta:
                    results.append(meta)
        return results
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("iTunes search failed for %s: %s", query, exc)
        return []
    finally:
        if owns_session:
            await client.aclose()
