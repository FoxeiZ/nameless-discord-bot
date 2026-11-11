from __future__ import annotations

from typing import NotRequired, TypedDict

__all__ = ["TrackMetadata"]


class TrackMetadata(TypedDict):
    """Normalized track information shared by the metadata, download and tagging stages."""

    id: str
    title: str
    artists: str
    album: str
    album_artist: str
    cover_url: str
    isrc: str
    genre: NotRequired[str]
    duration_ms: int
    release_date: NotRequired[str]
    track_number: NotRequired[int]
    disc_number: NotRequired[int]
    total_tracks: NotRequired[int]
    total_discs: NotRequired[int]
    copyright: NotRequired[str]
    service: NotRequired[str]
    enriched_title: NotRequired[str]
    enriched_artist: NotRequired[str]
    # external ids
    deezer_id: NotRequired[str]
    spotify_id: NotRequired[str]
    tidal_id: NotRequired[str]
    qobuz_id: NotRequired[str]
    external_links: NotRequired[dict[str, str]]
    # lyrics
    lyrics: NotRequired[str]
    lyrics_lrc: NotRequired[str]
    # replaygain
    replaygain_track_gain: NotRequired[str]
    replaygain_track_peak: NotRequired[str]
    replaygain_album_gain: NotRequired[str]
    replaygain_album_peak: NotRequired[str]
    _is_normalized: NotRequired[bool]
