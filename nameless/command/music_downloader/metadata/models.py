from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from nameless.command.music_downloader.metadata.matcher import TrackMatcher

__all__ = ["AlbumInfo", "MetadataProvider"]


@dataclass(eq=False, repr=False, slots=True)
class AlbumInfo:
    album: str = ""
    album_artist: str = ""
    release_year: str = ""
    track_number: str = ""
    genre: str = ""
    isrc: str = ""


class MetadataProvider(Protocol):
    async def lookup(
        self,
        *,
        title: str,
        artist: str,
        duration: float | None,
        matcher: TrackMatcher,
    ) -> AlbumInfo | None: ...
