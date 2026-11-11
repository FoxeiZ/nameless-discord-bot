from __future__ import annotations

from typing import TYPE_CHECKING, Final
from urllib.parse import urlparse

from nameless.command.music_downloader.links.deezer import DeezerResolver
from nameless.command.music_downloader.links.html_og import HtmlOgResolver
from nameless.command.music_downloader.links.itunes import ItunesResolver
from nameless.command.music_downloader.links.spotify import SpotifyResolver

if TYPE_CHECKING:
    from nameless.command.music_downloader.links.models import LinkResolver

__all__ = ["get_resolver", "resolve"]

_SPOTIFY_RESOLVER: Final[LinkResolver] = SpotifyResolver()
_DEEZER_RESOLVER: Final[LinkResolver] = DeezerResolver()
_ITUNES_RESOLVER: Final[LinkResolver] = ItunesResolver()
_HTML_OG_RESOLVER: Final[LinkResolver] = HtmlOgResolver()

_HOST_MAP: Final[dict[str, LinkResolver]] = {
    "open.spotify.com": _SPOTIFY_RESOLVER,
    "spotify.link": _SPOTIFY_RESOLVER,
    "deezer.com": _DEEZER_RESOLVER,
    "www.deezer.com": _DEEZER_RESOLVER,
    "deezer.page.link": _DEEZER_RESOLVER,
    "music.apple.com": _ITUNES_RESOLVER,
    "tidal.com": _HTML_OG_RESOLVER,
    "www.tidal.com": _HTML_OG_RESOLVER,
    "listen.tidal.com": _HTML_OG_RESOLVER,
    "qobuz.com": _HTML_OG_RESOLVER,
    "www.qobuz.com": _HTML_OG_RESOLVER,
    "open.qobuz.com": _HTML_OG_RESOLVER,
}


def _extract_host(url: str) -> str:
    cleaned = url.strip()
    if not cleaned:
        return ""
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    try:
        return (urlparse(cleaned).hostname or "").lower()
    except (ValueError, TypeError):
        return ""


def resolve(url: str) -> LinkResolver | None:
    """Return the LinkResolver registered for the URL's host, or None for unknown hosts."""

    host = _extract_host(url)
    return _HOST_MAP.get(host)


get_resolver = resolve
