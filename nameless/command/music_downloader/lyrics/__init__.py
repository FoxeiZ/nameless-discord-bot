from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from .base import LyricsBase
from .lrclib import LrcLibLyrics
from .musixmatch import MusixMatchLyrics
from .shazam import ShazamLyrics
from .spoti import SpotifyLyrics
from .youtubemusic import YouTubeMusicLyrics

if TYPE_CHECKING:
    from collections.abc import Callable
__all__ = [
    "LrcLibLyrics",
    "LyricsBase",
    "MusixMatchLyrics",
    "ShazamLyrics",
    "SpotifyLyrics",
    "YouTubeMusicLyrics",
    "get_lyrics",
]

logger = logging.getLogger("lyrics")

# every provider inherits LyricsBase.__init__, so one constructor signature serves all
PROVIDER_CLASSES: dict[str, Callable[..., LyricsBase]] = {
    "shazam": ShazamLyrics,
    "musixmatch": MusixMatchLyrics,
    "lrclib": LrcLibLyrics,
    "youtubemusic": YouTubeMusicLyrics,
    "spotify": SpotifyLyrics,
}


def get_lyrics(
    title: str,
    artist: str,
    spotify_id: str | None = None,
    video_id: str | None = None,
) -> str | None:
    providers: list[LyricsBase] = []
    for name, provider_cls in PROVIDER_CLASSES.items():
        if name == "spotify" and not spotify_id:
            continue
        if name == "youtubemusic" and not video_id:
            continue
        providers.append(provider_cls(title, artist, spotify_id=spotify_id, video_id=video_id))

    for provider in providers:
        try:
            lyrics = provider.get_synced()
            if lyrics:
                return lyrics
        except Exception as e:
            logger.warning(
                "failed fetching synced lyrics from %s: %s",
                getattr(provider, "name", type(provider).__name__),
                e,
            )

    for provider in providers:
        try:
            lyrics = provider.get_unsynced()
            if lyrics:
                return lyrics
        except Exception as e:
            logger.warning(
                "failed fetching unsynced lyrics from %s: %s",
                getattr(provider, "name", type(provider).__name__),
                e,
            )

    return None
