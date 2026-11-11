from __future__ import annotations

import html
import logging
import re
from typing import Final
from urllib.parse import urlparse

import httpx

from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink

__all__ = ["HtmlOgResolver"]

logger = logging.getLogger("MusicDownloaderLinks")

_OG_TITLE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'<meta\s+(?:property|name)=["\']og:title["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r'<meta\s+(?:property|name)=["\']og:image["\']\s+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_HTML_TITLE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"<title[^>]*>([^<]+)</title>",
    re.IGNORECASE,
)
_SEPARATOR_PATTERN: Final[re.Pattern[str]] = re.compile(r"\s*[-–—|:]\s*")
_BY_PATTERN: Final[re.Pattern[str]] = re.compile(r"^(.*?)\s+by\s+(.*?)(?:\s+on\s+.*)?$", re.IGNORECASE)

_HEADERS: Final[dict[str, str]] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


class HtmlOgResolver:
    """Fallback resolver parsing OpenGraph tags and page titles for services like Tidal and Qobuz."""

    async def resolve(self, url: str, session: httpx.AsyncClient | None = None) -> ResolvedLink | None:
        """Fetch the page and extract track metadata from OpenGraph or title tags."""

        owns_session = session is None
        client = session or httpx.AsyncClient(timeout=10.0, follow_redirects=True)
        try:
            response = await client.get(url, headers=_HEADERS)
            if response.status_code != 200:
                return None

            source = self._determine_source(url)
            return self.parse_html(response.text, source=source)
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("Failed to resolve HTML OG tags for %s: %s", url, exc)
            return None
        finally:
            if owns_session:
                await client.aclose()

    @staticmethod
    def _determine_source(url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        if "tidal.com" in host:
            return "tidal"
        if "qobuz.com" in host:
            return "qobuz"
        return "web"

    @classmethod
    def parse_html(cls, html_content: str, *, source: str = "web") -> ResolvedLink | None:
        """Extract title, artist, and cover art from HTML markup."""

        raw_title: str | None = None
        match_og = _OG_TITLE_PATTERN.search(html_content)
        if match_og:
            raw_title = html.unescape(match_og.group(1).strip())
        else:
            match_title = _HTML_TITLE_PATTERN.search(html_content)
            if match_title:
                raw_title = html.unescape(match_title.group(1).strip())

        if not raw_title:
            return None

        cover_url: str | None = None
        match_img = _OG_IMAGE_PATTERN.search(html_content)
        if match_img:
            cover_url = html.unescape(match_img.group(1).strip())

        title, artists = cls._split_title_and_artist(raw_title)
        if not title:
            return None

        metadata = LinkMetadata(
            title=title,
            artists=artists,
            album=None,
            duration_ms=None,
            isrc=None,
            cover_url=cover_url,
            source=source,
            release_year=None,
            track_number=1,
        )
        return ResolvedLink(tracks=[metadata], is_collection=False)

    @staticmethod
    def _split_title_and_artist(raw: str) -> tuple[str, list[str]]:
        # "Title by Artist on Apple Music"
        by_match = _BY_PATTERN.match(raw)
        if by_match:
            song_title = by_match.group(1).strip()
            artist = by_match.group(2).strip()
            return song_title, [artist] if artist else []

        # "The Weeknd - Blinding Lights" or "Blinding Lights | The Weeknd"
        parts = _SEPARATOR_PATTERN.split(raw)
        if len(parts) >= 2:
            left, right = parts[0].strip(), parts[1].strip()
            # typically either "Artist - Title" or "Title - Artist"
            return right, [left] if left else []

        return raw.strip(), []
