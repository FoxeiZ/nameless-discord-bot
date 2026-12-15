from __future__ import annotations

from nameless.command.music_downloader.lyrics.base import InnerTubeBase, LyricsBase
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence

__all__ = ["YouTubeMusicLyrics"]


def _dig(value: object, *path: str | int) -> object:
    current = value
    for step in path:
        if isinstance(step, int):
            items = as_sequence(current)
            if step >= len(items) or step < -len(items):
                return None
            current = items[step]
        else:
            mapping = as_mapping(current)
            if mapping is None:
                return None
            current = mapping.get(step)
    return current


def extract_lyrics_browse_id(data: object) -> str | None:
    """Find the `MPLY...` lyrics tab browse id in a YouTube Music next response."""

    tabs = as_sequence(
        _dig(
            data,
            "contents",
            "singleColumnMusicWatchNextResultsRenderer",
            "tabbedRenderer",
            "watchNextTabbedResultsRenderer",
            "tabs",
        )
    )
    for tab in tabs:
        tab_mapping = as_mapping(tab)
        if tab_mapping is None:
            continue
        renderer = as_mapping(tab_mapping.get("tabRenderer"))
        if renderer is None:
            continue
        title = renderer.get("title")
        if not isinstance(title, str) or title.lower() != "lyrics":
            continue
        endpoint = as_mapping(renderer.get("endpoint"))
        if endpoint is None:
            continue
        browse_endpoint = as_mapping(endpoint.get("browseEndpoint"))
        if browse_endpoint is None:
            continue
        browse_id = browse_endpoint.get("browseId")
        if isinstance(browse_id, str) and browse_id.startswith("MPLY"):
            return browse_id
    return None


def extract_lyrics_text(data: object) -> str | None:
    """Extract unsynced lyrics text from a YouTube Music lyrics browse response."""

    runs = as_sequence(
        _dig(
            data,
            "contents",
            "sectionListRenderer",
            "contents",
            0,
            "musicDescriptionShelfRenderer",
            "description",
            "runs",
        )
    )
    parts: list[str] = []
    for run in runs:
        mapping = as_mapping(run)
        if mapping is None:
            continue
        text = mapping.get("text")
        if isinstance(text, str):
            parts.append(text)
    joined = "".join(parts)
    return joined or None


class YouTubeMusicLyrics(LyricsBase):
    name: str = "YouTubeMusic"

    def get_synced(self) -> str | None:
        return None

    def get_unsynced(self) -> str | None:
        if not self.video_id:
            return None

        try:
            inner_tube = InnerTubeBase(session=self.session)
            next_payload = inner_tube.fetch_next(self.video_id)
            browse_id = extract_lyrics_browse_id(next_payload)
            if not browse_id:
                return None
            browse_payload = inner_tube.fetch_browse(browse_id)
            return extract_lyrics_text(browse_payload)
        except Exception as exc:
            self.logger.warning("YouTube Music lyrics lookup failed for %s: %s", self.video_id, exc)
            return None
