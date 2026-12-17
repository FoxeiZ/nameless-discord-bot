from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

    from nameless.command.music_downloader.models import TrackMetadata

__all__ = ["YtDlpTrack"]

_TOPIC_SUFFIX = " - Topic"
_THUMBNAIL_TEMPLATE = "https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _as_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _as_milliseconds(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return round(value * 1000)


def _first_text(*values: object) -> str:
    for value in values:
        text = _as_text(value)
        if text:
            return text
    return ""


def _strip_topic_suffix(name: str) -> str:
    if name.endswith(_TOPIC_SUFFIX):
        return name[: -len(_TOPIC_SUFFIX)].strip()
    return name


def _thumbnail_from_list(thumbnails: object) -> str:
    if not isinstance(thumbnails, list):
        return ""
    for entry in cast("list[object]", thumbnails):
        if not isinstance(entry, dict):
            continue
        url = _as_text(cast("dict[str, object]", entry).get("url"))
        if url:
            return url
    return ""


@dataclass(eq=False, repr=False, slots=True)
class YtDlpTrack:
    """Normalized view of a yt-dlp extract result.

    Flat search entries are sparse: `webpage_url`, `thumbnail` and `is_live` are
    usually `None`, so every field is filled with a safe fallback.
    """

    video_id: str
    webpage_url: str
    title: str
    artist: str
    uploader: str
    duration_ms: int
    thumbnail_url: str
    is_live: bool

    @classmethod
    def from_extraction(cls, info: Mapping[str, object]) -> YtDlpTrack:
        video_id = _as_text(info.get("id"))
        uploader = _first_text(info.get("uploader"), info.get("channel"))
        explicit_artist = _as_text(info.get("artist"))
        thumbnail = _as_text(info.get("thumbnail")) or _thumbnail_from_list(info.get("thumbnails"))

        return cls(
            video_id=video_id,
            webpage_url=_first_text(info.get("webpage_url"), info.get("url")),
            title=_as_text(info.get("title")),
            artist=explicit_artist or _strip_topic_suffix(uploader),
            uploader=uploader,
            duration_ms=_as_milliseconds(info.get("duration")),
            thumbnail_url=thumbnail or _THUMBNAIL_TEMPLATE.format(video_id=video_id),
            is_live=info.get("is_live") is True or info.get("live_status") == "is_live",
        )

    def to_track_metadata(self) -> TrackMetadata:
        return {
            "id": self.video_id,
            "title": self.title,
            "artists": self.artist,
            "album": "",
            "album_artist": self.artist,
            "cover_url": self.thumbnail_url,
            "isrc": "",
            "duration_ms": self.duration_ms,
            "service": "ytdlp",
            "external_links": {"webpage": self.webpage_url},
        }
