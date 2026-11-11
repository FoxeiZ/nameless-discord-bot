from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from nameless.command.music_downloader.metadata.matcher import TrackMatcher

__all__ = ["AlbumInfo", "MetadataProvider"]


@dataclass(eq=False, repr=False, slots=True)
class AlbumInfo:
    """Best-effort catalog data; every field is empty when unknown."""

    album: str = ""
    album_artist: str = ""
    release_year: str = ""
    track_number: str = ""
    genre: str = ""
    isrc: str = ""


class MetadataProvider(Protocol):
    """A third-party metadata source, always safe to call."""

    async def lookup(
        self,
        *,
        title: str,
        artist: str,
        duration: float | None,
        matcher: TrackMatcher,
    ) -> AlbumInfo | None: ...
