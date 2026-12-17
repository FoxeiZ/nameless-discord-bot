from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from nameless.command.music_downloader.metadata.enrich import AlbumInfo, enrich_from_providers
from nameless.command.music_downloader.metadata.itunes import ITunesMetadata
from nameless.command.music_downloader.metadata.matcher import TrackMatcher
from nameless.command.music_downloader.metadata.musixmatch import MusixMatchMetadata

if TYPE_CHECKING:
    from collections.abc import Callable

    from nameless.command.music_downloader.models import TrackMetadata


def _itunes_payload() -> dict[str, Any]:
    return {
        "resultCount": 2,
        "results": [
            {
                "trackName": "Blinding Lights",
                "artistName": "The Weeknd",
                "collectionName": "After Hours",
                "trackNumber": 4,
                "releaseDate": "2020-03-20T07:00:00Z",
                "primaryGenreName": "R&B/Soul",
                "trackTimeMillis": 200_040,
            },
            {
                "trackName": "Blinding Lights",
                "artistName": "Some Cover Band",
                "collectionName": "Covers",
                "trackNumber": 1,
                "releaseDate": "2021-01-01T00:00:00Z",
                "primaryGenreName": "Pop",
                "trackTimeMillis": 200_000,
            },
        ],
    }


def _mxm_track() -> dict[str, Any]:
    return {
        "track_name": "Blinding Lights",
        "artist_name": "The Weeknd",
        "album_name": "After Hours - Single",
        "track_isrc": "USUG11904206",
        "first_release_date": "2020-03-20",
        "track_length": 200,
        "track_number": 4,
        "primary_genres": {"music_genre_list": [{"music_genre": {"music_genre_name": "R&B/Soul"}}]},
    }


def _mxm_payload(track: dict[str, Any] | None, *, outer_status: int = 200) -> dict[str, Any]:
    return {
        "message": {
            "header": {"status_code": outer_status},
            "body": {
                "macro_calls": {
                    "matcher.track.get": {
                        "message": {
                            "header": {"status_code": 200},
                            "body": {"track": track} if track is not None else {},
                        }
                    }
                }
            },
        }
    }


def _token_payload(status: int = 200, value: str = "token") -> dict[str, Any]:
    return {
        "message": {
            "header": {"status_code": status},
            "body": {"user_token": value},
        }
    }


async def _lookup_itunes(payload: object, *, cache_size: int = 128) -> AlbumInfo | None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        provider = ITunesMetadata(session, cache_size=cache_size)
        return await provider.lookup(
            title="Blinding Lights",
            artist="The Weeknd",
            duration=200.0,
            matcher=TrackMatcher(),
        )


@pytest.mark.anyio
async def test_itunes_picks_the_matching_result() -> None:
    album = await _lookup_itunes(_itunes_payload())

    assert album is not None
    assert album.album == "After Hours"
    assert album.album_artist == "The Weeknd"
    assert album.release_year == "2020"
    assert album.track_number == "04"
    assert album.genre == "R&B/Soul"


@pytest.mark.anyio
async def test_itunes_rejects_results_from_other_artists() -> None:
    payload = {
        "resultCount": 1,
        "results": [
            {
                "trackName": "Blinding Lights",
                "artistName": "Some Cover Band",
                "collectionName": "Covers",
                "trackNumber": 1,
                "releaseDate": "2021-01-01T00:00:00Z",
                "trackTimeMillis": 200_000,
            }
        ],
    }

    assert await _lookup_itunes(payload) is None


@pytest.mark.anyio
async def test_itunes_tolerates_malformed_payloads() -> None:
    assert await _lookup_itunes(["not", "an", "object"]) is None
    assert await _lookup_itunes({"results": "nope"}) is None


@pytest.mark.anyio
async def test_itunes_returns_none_on_http_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        provider = ITunesMetadata(session)
        assert (
            await provider.lookup(
                title="Blinding Lights",
                artist="The Weeknd",
                duration=200.0,
                matcher=TrackMatcher(),
            )
            is None
        )


@pytest.mark.anyio
async def test_itunes_caches_results_per_query() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_itunes_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        provider = ITunesMetadata(session)
        for _ in range(2):
            await provider.lookup(
                title="Blinding Lights",
                artist="The Weeknd",
                duration=200.0,
                matcher=TrackMatcher(),
            )

    assert calls == 1


def _mxm_handler(
    track: dict[str, Any] | None,
    *,
    token_status: int = 200,
    calls: dict[str, int] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            key = request.url.path.rsplit("/", 1)[-1]
            calls[key] = calls.get(key, 0) + 1
        if request.url.path.endswith("/token.get"):
            return httpx.Response(200, json=_token_payload(token_status))
        return httpx.Response(200, json=_mxm_payload(track))

    return handler


@pytest.mark.anyio
async def test_musixmatch_maps_a_validated_track() -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(_mxm_handler(_mxm_track()))) as session:
        provider = MusixMatchMetadata(session)
        album = await provider.lookup(
            title="Blinding Lights",
            artist="The Weeknd",
            duration=200.0,
            matcher=TrackMatcher(),
        )

    assert album is not None
    assert album.album == "After Hours"
    assert album.album_artist == "The Weeknd"
    assert album.release_year == "2020"
    assert album.track_number == "04"
    assert album.genre == "R&B/Soul"
    assert album.isrc == "USUG11904206"


@pytest.mark.anyio
async def test_musixmatch_rejects_the_shared_token_bogus_track() -> None:
    # the public desktop token has been observed returning this track for every query
    drake = {
        "track_name": "NOKIA",
        "artist_name": "Drake",
        "album_name": "$ome $exy $ongs 4 U",
        "track_isrc": None,
    }

    async with httpx.AsyncClient(transport=httpx.MockTransport(_mxm_handler(drake))) as session:
        provider = MusixMatchMetadata(session)
        album = await provider.lookup(title="pa!", artist="SEE", duration=None, matcher=TrackMatcher())

    assert album is None


@pytest.mark.anyio
async def test_musixmatch_returns_none_when_the_token_fails() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_mxm_handler(_mxm_track(), token_status=401))
    ) as session:
        provider = MusixMatchMetadata(session)
        album = await provider.lookup(
            title="Blinding Lights",
            artist="The Weeknd",
            duration=200.0,
            matcher=TrackMatcher(),
        )

    assert album is None


@pytest.mark.anyio
async def test_musixmatch_renews_an_expired_token_once() -> None:
    calls: dict[str, int] = {}
    lookup_statuses = [401, 200]

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path.rsplit("/", 1)[-1]
        calls[key] = calls.get(key, 0) + 1
        if request.url.path.endswith("/token.get"):
            return httpx.Response(200, json=_token_payload(200, f"token-{calls[key]}"))
        status = lookup_statuses.pop(0)
        return httpx.Response(200, json=_mxm_payload(_mxm_track(), outer_status=status))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        provider = MusixMatchMetadata(session)
        album = await provider.lookup(
            title="Blinding Lights",
            artist="The Weeknd",
            duration=200.0,
            matcher=TrackMatcher(),
        )

    assert album is not None
    assert calls["token.get"] == 2
    assert calls["macro.subtitles.get"] == 2


@pytest.mark.anyio
async def test_musixmatch_caches_results_and_the_token() -> None:
    calls: dict[str, int] = {}
    handler = _mxm_handler(_mxm_track(), calls=calls)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
        provider = MusixMatchMetadata(session)
        for _ in range(2):
            await provider.lookup(
                title="Blinding Lights",
                artist="The Weeknd",
                duration=200.0,
                matcher=TrackMatcher(),
            )

    assert calls["token.get"] == 1
    assert calls["macro.subtitles.get"] == 1


class StubProvider:
    def __init__(
        self,
        result: AlbumInfo | None = None,
        *,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self.result = result
        self.error = error
        self.delay = delay
        self.calls = 0

    async def lookup(
        self,
        *,
        title: str,
        artist: str,
        duration: float | None,
        matcher: TrackMatcher,
    ) -> AlbumInfo | None:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.result


def _metadata() -> TrackMetadata:
    return {
        "id": "abc",
        "title": "Blinding Lights",
        "artists": "The Weeknd",
        "album": "",
        "album_artist": "",
        "cover_url": "",
        "isrc": "",
        "duration_ms": 200_000,
    }


@pytest.mark.anyio
async def test_enrichment_disabled_makes_no_calls() -> None:
    provider = StubProvider(AlbumInfo(album="After Hours"))

    result = await enrich_from_providers(
        _metadata(),
        enabled=False,
        providers=[provider],
        matcher=TrackMatcher(),
        timeout=5,
    )

    assert result is None
    assert provider.calls == 0


@pytest.mark.anyio
async def test_enrichment_without_a_title_makes_no_calls() -> None:
    provider = StubProvider(AlbumInfo(album="After Hours"))
    metadata = _metadata()
    metadata["title"] = ""

    result = await enrich_from_providers(
        metadata,
        enabled=True,
        providers=[provider],
        matcher=TrackMatcher(),
        timeout=5,
    )

    assert result is None
    assert provider.calls == 0


@pytest.mark.anyio
async def test_enrichment_merges_complementary_providers() -> None:
    first = StubProvider(AlbumInfo(genre="R&B/Soul", isrc="USUG11904206"))
    second = StubProvider(AlbumInfo(album="After Hours", album_artist="The Weeknd", track_number="04"))

    result = await enrich_from_providers(
        _metadata(),
        enabled=True,
        providers=[first, second],
        matcher=TrackMatcher(),
        timeout=5,
    )

    assert result is not None
    assert result.album == "After Hours"
    assert result.album_artist == "The Weeknd"
    assert result.genre == "R&B/Soul"
    assert result.isrc == "USUG11904206"
    assert result.track_number == "04"


@pytest.mark.anyio
async def test_enrichment_survives_a_failing_provider() -> None:
    failing = StubProvider(error=RuntimeError("provider down"))
    working = StubProvider(AlbumInfo(album="After Hours"))

    result = await enrich_from_providers(
        _metadata(),
        enabled=True,
        providers=[failing, working],
        matcher=TrackMatcher(),
        timeout=5,
    )

    assert result is not None
    assert result.album == "After Hours"
    assert failing.calls == 1
    assert working.calls == 1


@pytest.mark.anyio
async def test_enrichment_honours_the_timeout() -> None:
    slow = StubProvider(AlbumInfo(album="After Hours"), delay=5)

    result = await enrich_from_providers(
        _metadata(),
        enabled=True,
        providers=[slow],
        matcher=TrackMatcher(),
        timeout=0.01,
    )

    assert result is None


@pytest.mark.anyio
async def test_enrichment_returns_none_when_every_provider_is_empty() -> None:
    result = await enrich_from_providers(
        _metadata(),
        enabled=True,
        providers=[StubProvider(None), StubProvider(AlbumInfo())],
        matcher=TrackMatcher(),
        timeout=5,
    )

    assert result is None
