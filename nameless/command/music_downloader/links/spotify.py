from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

import httpx

from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence, dig

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["SpotifyResolver"]

logger = logging.getLogger("MusicDownloaderLinks")

_PATH_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"/(?P<kind>track|album|playlist|artist)/(?P<id>[a-zA-Z0-9]+)",
    re.IGNORECASE,
)
_SCRIPT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'<script\s+id="__NEXT_DATA__"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_HEADERS: Final[dict[str, str]] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class SpotifyResolver:
    """Extract metadata from Spotify URLs using embed page state."""

    async def resolve(self, url: str, session: httpx.AsyncClient | None = None) -> ResolvedLink | None:
        """Resolve a Spotify track, album, or playlist URL into normalized metadata."""

        owns_session = session is None
        client = session or httpx.AsyncClient(timeout=10.0, follow_redirects=True)
        try:
            target_url = await self._follow_shortener_if_needed(client, url)
            parsed_path = urlparse(target_url).path
            match = _PATH_PATTERN.search(parsed_path)
            if not match:
                return None

            kind = match.group("kind").lower()
            entity_id = match.group("id")
            embed_url = f"https://open.spotify.com/embed/{kind}/{entity_id}"

            response = await client.get(embed_url, headers=_HEADERS)
            if response.status_code != 200:
                logger.debug("Spotify embed returned HTTP %d for %s", response.status_code, embed_url)
                return None

            return self.parse_embed_html(response.text)
        except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
            logger.debug("Failed to resolve Spotify link %s: %s", url, exc)
            return None
        finally:
            if owns_session:
                await client.aclose()

    @staticmethod
    async def _follow_shortener_if_needed(client: httpx.AsyncClient, url: str) -> str:
        parsed = urlparse(url)
        if "spotify.link" in (parsed.hostname or "").lower():
            response = await client.head(url, headers=_HEADERS)
            return str(response.url)
        return url

    @classmethod
    def parse_embed_html(cls, html: str) -> ResolvedLink | None:
        """Parse Spotify embed HTML containing __NEXT_DATA__ payload."""

        match = _SCRIPT_PATTERN.search(html)
        if not match:
            return None

        try:
            payload: object = json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            return None

        entity = dig(payload, "props", "pageProps", "state", "data", "entity")
        if entity is None:
            return None

        entity_type = str(entity.get("type", "")).lower()

        if entity_type == "track":
            return cls._parse_track(entity)
        if entity_type in ("album", "playlist", "artist"):
            return cls._parse_collection(entity)

        return None

    @staticmethod
    def _parse_track(entity: Mapping[str, object]) -> ResolvedLink | None:
        title = str(entity.get("name") or entity.get("title") or "").strip()
        if not title:
            return None

        artists: list[str] = []
        for artist_item in as_sequence(entity.get("artists")):
            artist = as_mapping(artist_item)
            if artist is None:
                continue
            artist_name = artist.get("name")
            if isinstance(artist_name, str) and artist_name.strip():
                artists.append(artist_name.strip())

        duration_val = entity.get("duration")
        duration_ms = int(duration_val) if isinstance(duration_val, (int, float)) else None

        release_year: int | None = None
        release_date = as_mapping(entity.get("releaseDate"))
        if release_date is not None:
            iso_string = release_date.get("isoString")
            if isinstance(iso_string, str) and len(iso_string) >= 4 and iso_string[:4].isdigit():
                release_year = int(iso_string[:4])

        cover_url: str | None = None
        visual = as_mapping(entity.get("visualIdentity"))
        if visual is not None:
            images = as_sequence(visual.get("image"))
            if images:
                first_img = as_mapping(images[0])
                if first_img is not None:
                    url = first_img.get("url")
                    if isinstance(url, str):
                        cover_url = url

        metadata = LinkMetadata(
            title=title,
            artists=artists,
            album=None,
            duration_ms=duration_ms,
            isrc=None,
            cover_url=cover_url,
            source="spotify",
            release_year=release_year,
            track_number=1,
        )
        return ResolvedLink(tracks=[metadata], is_collection=False)

    @staticmethod
    def _parse_collection(entity: Mapping[str, object]) -> ResolvedLink | None:
        collection_title = str(entity.get("name") or entity.get("title") or "").strip()
        track_list = as_sequence(entity.get("trackList"))
        if not track_list:
            return None

        tracks: list[LinkMetadata] = []
        for index, item in enumerate(track_list, start=1):
            entry = as_mapping(item)
            if entry is None:
                continue
            title = str(entry.get("title") or entry.get("name") or "").strip()
            if not title:
                continue

            subtitle = str(entry.get("subtitle") or "").strip()
            artists = [subtitle] if subtitle else []

            duration_val = entry.get("duration")
            duration_ms = int(duration_val) if isinstance(duration_val, (int, float)) else None

            tracks.append(
                LinkMetadata(
                    title=title,
                    artists=artists,
                    album=collection_title or None,
                    duration_ms=duration_ms,
                    isrc=None,
                    cover_url=None,
                    source="spotify",
                    release_year=None,
                    track_number=index,
                )
            )

        if not tracks:
            return None

        return ResolvedLink(
            tracks=tracks,
            collection_title=collection_title or None,
            is_collection=True,
        )
