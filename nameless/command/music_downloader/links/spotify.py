from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

import httpx

from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink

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
            payload = json.loads(match.group(1))
        except (json.JSONDecodeError, ValueError):
            return None

        if not isinstance(payload, dict):
            return None

        entity = payload.get("props", {}).get("pageProps", {}).get("state", {}).get("data", {}).get("entity")
        if not isinstance(entity, dict):
            return None

        entity_dict: Mapping[str, object] = entity
        entity_type = str(entity_dict.get("type", "")).lower()

        if entity_type == "track":
            return cls._parse_track(entity_dict)
        if entity_type in ("album", "playlist", "artist"):
            return cls._parse_collection(entity_dict)

        return None

    @staticmethod
    def _parse_track(entity: Mapping[str, object]) -> ResolvedLink | None:
        title = str(entity.get("name") or entity.get("title") or "").strip()
        if not title:
            return None

        artists: list[str] = []
        raw_artists = entity.get("artists")
        if isinstance(raw_artists, list):
            for artist_item in raw_artists:
                if isinstance(artist_item, dict):
                    artist_name = artist_item.get("name")
                    if isinstance(artist_name, str) and artist_name.strip():
                        artists.append(artist_name.strip())

        duration_val = entity.get("duration")
        duration_ms = int(duration_val) if isinstance(duration_val, (int, float)) else None

        release_year: int | None = None
        release_date = entity.get("releaseDate")
        if isinstance(release_date, dict):
            iso_string = release_date.get("isoString")
            if isinstance(iso_string, str) and len(iso_string) >= 4 and iso_string[:4].isdigit():
                release_year = int(iso_string[:4])

        cover_url: str | None = None
        visual_identity = entity.get("visualIdentity")
        if isinstance(visual_identity, dict):
            images = visual_identity.get("image")
            if isinstance(images, list) and images:
                first_img = images[0]
                if isinstance(first_img, dict) and isinstance(first_img.get("url"), str):
                    cover_url = str(first_img["url"])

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
        track_list = entity.get("trackList")
        if not isinstance(track_list, list) or not track_list:
            return None

        tracks: list[LinkMetadata] = []
        for index, item in enumerate(track_list, start=1):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or item.get("name") or "").strip()
            if not title:
                continue

            subtitle = str(item.get("subtitle") or "").strip()
            artists = [subtitle] if subtitle else []

            duration_val = item.get("duration")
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
