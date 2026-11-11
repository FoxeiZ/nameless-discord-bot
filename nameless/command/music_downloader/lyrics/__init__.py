import logging

from .base import LyricsBase
from .lrclib import LrcLibLyrics
from .musixmatch import MusixMatchLyrics
from .shazam import ShazamLyrics
from .spoti import SpotifyLyrics

__all__ = [
    "LrcLibLyrics",
    "LyricsBase",
    "MusixMatchLyrics",
    "ShazamLyrics",
    "SpotifyLyrics",
    "get_lyrics",
]

logger = logging.getLogger("lyrics")

PROVIDER_CLASSES = {
    "shazam": ShazamLyrics,
    "musixmatch": MusixMatchLyrics,
    "lrclib": LrcLibLyrics,
    "spotify": SpotifyLyrics,
}


def get_lyrics(title: str, artist: str, spotify_id: str | None = None) -> str | None:
    _providers = []
    for name, provider_cls in PROVIDER_CLASSES.items():
        if name == "spotify" and not spotify_id:
            continue
        try:
            _providers.append(provider_cls(title, artist, spotify_id=spotify_id))
        except TypeError:
            _providers.append(provider_cls(title, artist))

    for provider in _providers:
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

    for provider in _providers:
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
