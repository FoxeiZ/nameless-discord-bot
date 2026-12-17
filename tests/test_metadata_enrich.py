from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from nameless.command.music_downloader.exceptions import TrackUnavailableError
from nameless.command.music_downloader.metadata.enrich import AlbumInfo, apply_enrichment, resolve_album

if TYPE_CHECKING:
    from nameless.command.music_downloader.metadata.innertube import JsonObject
    from nameless.command.music_downloader.models import TrackMetadata
    from nameless.command.music_downloader.ytdlp.options import FlatMode


def _browse_payload(album: str = "Kakeashi", artist: str = "SEE", year: str = "2025") -> JsonObject:
    return {
        "contents": {
            "twoColumnBrowseResultsRenderer": {
                "tabs": [
                    {
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {
                                    "contents": [
                                        {"musicShelfRenderer": {}},
                                        {
                                            "musicResponsiveHeaderRenderer": {
                                                "title": {"runs": [{"text": album}]},
                                                "straplineTextOne": {"runs": [{"text": artist}]},
                                                "subtitle": {"runs": [{"text": "EP"}, {"text": " • "}, {"text": year}]},
                                            }
                                        },
                                    ]
                                }
                            }
                        }
                    }
                ]
            }
        }
    }


def _next_payload(album_id: str | None = "MPREb_test") -> JsonObject:
    if album_id is None:
        return {"contents": {"items": [{"browseEndpoint": {"browseId": "UC_artist"}}]}}
    return {"contents": {"items": [{"browseEndpoint": {"browseId": album_id}}]}}


class StubInnerTube:
    def __init__(self, next_payload: JsonObject | None, browse_payload: JsonObject | None) -> None:
        self.next_payload = next_payload
        self.browse_payload = browse_payload
        self.next_calls: list[str] = []
        self.browse_calls: list[str] = []

    async def fetch_next(self, video_id: str) -> JsonObject | None:
        self.next_calls.append(video_id)
        return self.next_payload

    async def fetch_browse(self, browse_id: str) -> JsonObject | None:
        self.browse_calls.append(browse_id)
        return self.browse_payload


class StubExtractor:
    def __init__(self, entries: list[dict[str, Any]] | None = None, error: Exception | None = None) -> None:
        self.entries = entries or []
        self.error = error
        self.urls: list[str] = []

    async def extract(
        self,
        url: str,
        *,
        flat: FlatMode,
        noplaylist: bool,
        playlist_limit: int | None = None,
    ) -> dict[str, Any]:
        self.urls.append(url)
        if self.error is not None:
            raise self.error
        return {"entries": self.entries}


class SlowInnerTube(StubInnerTube):
    async def fetch_next(self, video_id: str) -> JsonObject | None:
        await asyncio.sleep(5)
        return None


@pytest.mark.anyio
async def test_resolve_album_uses_the_playlist_order_for_the_track_number() -> None:
    client = StubInnerTube(_next_payload(), _browse_payload())
    extractor = StubExtractor([{"id": "first"}, {"id": "current"}, {"id": "third"}])

    album = await resolve_album("current", client=client, extractor=extractor)

    assert album is not None
    assert album.album == "Kakeashi"
    assert album.album_artist == "SEE"
    assert album.release_year == "2025"
    assert album.track_number == "02"
    assert client.browse_calls == ["MPREb_test"]
    assert extractor.urls == ["https://music.youtube.com/browse/MPREb_test"]


@pytest.mark.anyio
async def test_resolve_album_prefers_supplied_track_ids() -> None:
    client = StubInnerTube(_next_payload(), _browse_payload())
    extractor = StubExtractor(error=AssertionError("must not be called"))

    album = await resolve_album("b", client=client, extractor=extractor, track_ids=["a", "b"])

    assert album is not None
    assert album.track_number == "02"
    assert extractor.urls == []


@pytest.mark.anyio
async def test_resolve_album_returns_none_without_an_album_entity() -> None:
    album = await resolve_album("abc", client=StubInnerTube(_next_payload(None), _browse_payload()))

    assert album is None


@pytest.mark.anyio
async def test_resolve_album_returns_none_for_a_malformed_browse_payload() -> None:
    album = await resolve_album("abc", client=StubInnerTube(_next_payload(), {"unexpected": True}))

    assert album is None


@pytest.mark.anyio
async def test_resolve_album_returns_none_when_fetch_fails() -> None:
    album = await resolve_album("abc", client=StubInnerTube(None, None))

    assert album is None


@pytest.mark.anyio
async def test_resolve_album_keeps_header_when_the_track_list_fails() -> None:
    client = StubInnerTube(_next_payload(), _browse_payload())
    extractor = StubExtractor(error=TrackUnavailableError("no playlist"))

    album = await resolve_album("current", client=client, extractor=extractor)

    assert album is not None
    assert album.album == "Kakeashi"
    assert album.track_number == ""


@pytest.mark.anyio
async def test_resolve_album_leaves_the_track_number_blank_when_the_id_is_missing() -> None:
    client = StubInnerTube(_next_payload(), _browse_payload())
    extractor = StubExtractor([{"id": "first"}, {"id": "second"}])

    album = await resolve_album("not-in-the-album", client=client, extractor=extractor)

    assert album is not None
    assert album.track_number == ""


@pytest.mark.anyio
async def test_resolve_album_honours_the_timeout() -> None:
    client = SlowInnerTube(_next_payload(), _browse_payload())

    album = await resolve_album("abc", client=client, timeout=0.01)

    assert album is None


def _metadata() -> TrackMetadata:
    return {
        "id": "abc",
        "title": "pa!",
        "artists": "SEE",
        "album": "",
        "album_artist": "",
        "cover_url": "",
        "isrc": "",
        "duration_ms": 200_000,
    }


def test_apply_enrichment_sets_every_provided_field() -> None:
    metadata = _metadata()

    apply_enrichment(
        metadata,
        AlbumInfo(
            album="Kakeashi",
            album_artist="SEE",
            release_year="2025",
            track_number="02",
            genre="J-Pop",
            isrc="JPXX02500001",
        ),
    )

    assert metadata["album"] == "Kakeashi"
    assert metadata["album_artist"] == "SEE"
    assert metadata.get("release_date") == "2025"
    assert metadata.get("track_number") == 2
    assert metadata.get("genre") == "J-Pop"
    assert metadata["isrc"] == "JPXX02500001"


def test_apply_enrichment_does_not_overwrite_known_values() -> None:
    metadata = _metadata()
    metadata["album"] = "Existing Album"
    metadata["album_artist"] = "Existing Artist"
    metadata["release_date"] = "2020-01-01"
    metadata["track_number"] = 9
    metadata["isrc"] = "EXISTING"
    metadata["genre"] = "Existing Genre"

    apply_enrichment(
        metadata,
        AlbumInfo(
            album="Kakeashi",
            album_artist="SEE",
            release_year="2025",
            track_number="02",
            genre="J-Pop",
            isrc="NEW",
        ),
    )

    assert metadata["album"] == "Existing Album"
    assert metadata["album_artist"] == "Existing Artist"
    assert metadata["release_date"] == "2020-01-01"
    assert metadata["track_number"] == 9
    assert metadata["genre"] == "Existing Genre"
    assert metadata["isrc"] == "EXISTING"


def test_apply_enrichment_ignores_an_unparseable_track_number() -> None:
    metadata = _metadata()

    apply_enrichment(metadata, AlbumInfo(track_number="not-a-number"))

    assert "track_number" not in metadata


def test_apply_enrichment_parses_a_slash_track_number() -> None:
    metadata = _metadata()

    apply_enrichment(metadata, AlbumInfo(track_number="7/12"))

    assert metadata.get("track_number") == 7
