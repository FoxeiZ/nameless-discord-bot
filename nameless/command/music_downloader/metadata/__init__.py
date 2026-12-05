from __future__ import annotations

from nameless.command.music_downloader.metadata.enrich import (
    AlbumInfo,
    apply_enrichment,
    enrich_from_providers,
    resolve_album,
)
from nameless.command.music_downloader.metadata.matcher import MatchResult, TrackMatcher, clean_album_name

__all__ = [
    "AlbumInfo",
    "MatchResult",
    "TrackMatcher",
    "apply_enrichment",
    "clean_album_name",
    "enrich_from_providers",
    "resolve_album",
]
