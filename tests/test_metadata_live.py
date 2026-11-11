from __future__ import annotations

import httpx
import pytest
from nameless.command.music_downloader.metadata.enrich import resolve_album
from nameless.command.music_downloader.metadata.innertube import InnerTubeClient, find_album_browse_id
from nameless.command.music_downloader.metadata.itunes import ITunesMetadata
from nameless.command.music_downloader.metadata.matcher import TrackMatcher
from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.config import NamelessMusicDownloaderConfig

# YouTube Music album track from the review's verified fixture
_ALBUM_TRACK = "iyilehKHCKg"
# ordinary YouTube upload: verified to have no album entity
_NO_ALBUM_TRACK = "fHI8X4OXluQ"


@pytest.mark.anyio
async def test_live_album_track_resolves_album_metadata(run_ytdlp: None) -> None:
    async with httpx.AsyncClient(timeout=30) as session:
        client = InnerTubeClient(session)
        extractor = YtDlpClient(NamelessMusicDownloaderConfig())

        album = await resolve_album(_ALBUM_TRACK, client=client, extractor=extractor, timeout=60)

    assert album is not None
    assert album.album == "Kakeashi"
    assert album.album_artist == "SEE"
    assert album.release_year == "2025"
    assert album.track_number == "02"


@pytest.mark.anyio
async def test_live_ordinary_video_has_no_album(run_ytdlp: None) -> None:
    async with httpx.AsyncClient(timeout=30) as session:
        client = InnerTubeClient(session)

        next_payload = await client.fetch_next(_NO_ALBUM_TRACK)
        album = await resolve_album(_NO_ALBUM_TRACK, client=client, timeout=30)

    assert next_payload is not None
    assert find_album_browse_id(next_payload) is None
    assert album is None


@pytest.mark.anyio
async def test_live_itunes_resolves_a_known_song(run_ytdlp: None) -> None:
    async with httpx.AsyncClient(timeout=30) as session:
        provider = ITunesMetadata(session)
        album = await provider.lookup(
            title="Blinding Lights",
            artist="The Weeknd",
            duration=200.0,
            matcher=TrackMatcher(),
        )

    assert album is not None
    assert album.album_artist == "The Weeknd"
    assert album.album
