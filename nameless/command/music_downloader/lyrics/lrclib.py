# ruff: noqa: E501
from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, TypedDict, cast

from nameless.command.music_downloader.lyrics.base import LyricsBase
from nameless.command.music_downloader.metadata.jsonutil import as_mapping, as_sequence
from nameless.command.music_downloader.metadata.matcher import TrackMatcher

if TYPE_CHECKING:

    class LrcLibResponse(TypedDict):
        id: str
        name: str
        trackName: str
        artistName: str
        albumName: str
        duration: float
        instrumental: bool
        plainLyrics: str
        syncedLyrics: str


class LrcLibLyrics(LyricsBase):
    BASE_URL = "https://lrclib.net/api"
    HEADERS: ClassVar = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
        "Accept": "application/json",
    }

    name: str = "LrcLib"

    def post_init(self):
        super().post_init()
        # retries = Retry(total=5, backoff_factor=1, status_forcelist=[500, 502, 503, 504])
        # self.session.mount("https://", HTTPAdapter(max_retries=retries))
        # self.session.headers.update(self.HEADERS)

    def find_lyrics(
        self,
        *,
        q: str = "",
        track_name: str = "",
        artist_name: str = "",
        album_name: str = "",
    ) -> LrcLibResponse | None:
        params = {
            "q": q,
            "track_name": track_name,
            "artist_name": artist_name,
            "album_name": album_name,
        }
        try:
            response = self.session.get(
                self.BASE_URL + "/search",
                params=params,
                # timeout=10,
            )
            response.raise_for_status()
            data = as_sequence(response.json())
            matcher = TrackMatcher()
            for item in data:
                mapping = as_mapping(item)
                if mapping is None:
                    continue
                got_track = mapping.get("track_name") or mapping.get("trackName")
                got_artist = mapping.get("artist_name") or mapping.get("artistName")
                if not isinstance(got_track, str) or not isinstance(got_artist, str):
                    continue
                duration = mapping.get("duration")
                candidate_duration = (
                    float(duration)
                    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0
                    else None
                )
                result = matcher.evaluate_candidate(
                    track_name,
                    artist_name,
                    None,
                    got_track,
                    got_artist,
                    candidate_duration,
                )
                if result.passed:
                    return cast("LrcLibResponse", mapping)
            return None
        except Exception as e:
            self.logger.error(repr(e))
            return None

    def lyrics_data(self) -> LrcLibResponse | None:
        if self.cache is None:
            self.cache = self.find_lyrics(
                track_name=self.title or "",
                artist_name=self.artist or "",
                # album_name=self.album,
            )

        return self.cache

    def get_unsynced(self) -> str | None:
        data = self.lyrics_data()
        if data:
            return data.get("plainLyrics", None)

    def get_synced(self) -> str | None:
        data = self.lyrics_data()
        if data:
            return data.get("syncedLyrics", None)
