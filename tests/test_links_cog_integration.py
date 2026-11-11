from __future__ import annotations

from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.music_downloader import MusicDownloaderCommand
from nameless.command.music_downloader.downloader.downloader import MusicDownloader
from nameless.command.music_downloader.exceptions import NoConfidentMatchError, UnsupportedUrlError
from nameless.command.music_downloader.links.convert import ConversionResult, RankedCandidate
from nameless.command.music_downloader.links.models import LinkMetadata, ResolvedLink
from nameless.command.music_downloader.ytdlp.models import YtDlpTrack
from nameless.config import nameless_config
from nameless.nameless import Nameless


def _make_dummy_track(video_id: str, title: str, artist: str) -> YtDlpTrack:
    return YtDlpTrack(
        video_id=video_id,
        webpage_url=f"https://www.youtube.com/watch?v={video_id}",
        title=title,
        artist=artist,
        uploader=artist,
        duration_ms=200000,
        thumbnail_url="https://example.com/thumb.jpg",
        is_live=False,
    )


@pytest.fixture
def cog() -> MusicDownloaderCommand:
    bot = cast("Nameless", MagicMock(spec=Nameless))
    return MusicDownloaderCommand(bot)


@pytest.fixture
def mock_controller() -> AsyncMock:
    controller = AsyncMock()
    status_mock = MagicMock()
    # status_context is an async context manager
    cm = AsyncMock()
    cm.__aenter__.return_value = status_mock
    cm.__aexit__.return_value = None
    controller.status_context = MagicMock(return_value=cm)
    return controller


@pytest.mark.asyncio
async def test_resolve_metadata_converts_single_spotify_track(
    cog: MusicDownloaderCommand,
    mock_controller: AsyncMock,
) -> None:
    downloader = MagicMock(spec=MusicDownloader)
    url = "https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b"

    meta = LinkMetadata(
        title="Blinding Lights",
        artists=["The Weeknd"],
        duration_ms=200040,
        source="spotify",
    )
    resolved = ResolvedLink(tracks=[meta], is_collection=False)

    chosen_track = _make_dummy_track("0VjIjW4GlUZAMYd2vXMi3b", "Blinding Lights", "The Weeknd")
    conv_result = ConversionResult(
        track=chosen_track,
        candidates=[
            RankedCandidate(track=chosen_track, score=1.0, artist_score=1.0, title_score=1.0, duration_score=1.0)
        ],
        requires_choice=False,
    )

    spotify_patch = patch(
        "nameless.command.music_downloader.links.router.SpotifyResolver.resolve",
        new=AsyncMock(return_value=resolved),
    )
    with spotify_patch, patch("nameless.command.music_downloader.convert", new=AsyncMock(return_value=conv_result)):
        name, tracks, info = await cog._resolve_metadata(downloader, url, mock_controller)

    assert name == "Blinding Lights"
    assert len(tracks) == 1
    assert tracks[0]["id"] == "0VjIjW4GlUZAMYd2vXMi3b"
    assert tracks[0]["title"] == "Blinding Lights"
    assert tracks[0].get("service") == "ytdlp"
    assert info["type"] == "track"
    mock_controller.update_title.assert_called()


@pytest.mark.asyncio
async def test_resolve_metadata_expands_album_collection(
    cog: MusicDownloaderCommand,
    mock_controller: AsyncMock,
) -> None:
    downloader = MagicMock(spec=MusicDownloader)
    url = "https://open.spotify.com/album/4yP0hdKOJeuuuWPvtNwAr9"

    meta1 = LinkMetadata(title="Track 1", artists=["Artist A"], source="spotify")
    meta2 = LinkMetadata(title="Track 2", artists=["Artist A"], source="spotify")
    resolved = ResolvedLink(tracks=[meta1, meta2], collection_title="My Album", is_collection=True)

    t1 = _make_dummy_track("id1", "Track 1", "Artist A")
    t2 = _make_dummy_track("id2", "Track 2", "Artist A")

    def mock_convert_impl(meta: LinkMetadata, *args: object, **kwargs: object) -> ConversionResult:
        t = t1 if meta.title == "Track 1" else t2
        return ConversionResult(track=t, candidates=[], requires_choice=False)

    spotify_patch = patch(
        "nameless.command.music_downloader.links.router.SpotifyResolver.resolve",
        new=AsyncMock(return_value=resolved),
    )
    convert_patch = patch(
        "nameless.command.music_downloader.convert",
        new=AsyncMock(side_effect=mock_convert_impl),
    )
    with spotify_patch, convert_patch:
        name, tracks, info = await cog._resolve_metadata(downloader, url, mock_controller)

    assert name == "My Album"
    assert len(tracks) == 2
    assert tracks[0]["title"] == "Track 1"
    assert tracks[1]["title"] == "Track 2"
    assert info["type"] == "album"


@pytest.mark.asyncio
async def test_resolve_metadata_requires_choice_returns_playlist_options(
    cog: MusicDownloaderCommand,
    mock_controller: AsyncMock,
) -> None:
    downloader = MagicMock(spec=MusicDownloader)
    url = "https://deezer.com/track/12345"

    meta = LinkMetadata(title="Song", artists=["Artist"], source="deezer")
    resolved = ResolvedLink(tracks=[meta], is_collection=False)

    c1 = _make_dummy_track("c1", "Song (Official)", "Artist")
    c2 = _make_dummy_track("c2", "Song (Audio)", "Artist")

    conv_result = ConversionResult(
        track=None,
        candidates=[
            RankedCandidate(track=c1, score=0.92, artist_score=1.0, title_score=0.9, duration_score=1.0),
            RankedCandidate(track=c2, score=0.91, artist_score=1.0, title_score=0.9, duration_score=1.0),
        ],
        requires_choice=True,
    )

    deezer_patch = patch(
        "nameless.command.music_downloader.links.router.DeezerResolver.resolve",
        new=AsyncMock(return_value=resolved),
    )
    with deezer_patch, patch("nameless.command.music_downloader.convert", new=AsyncMock(return_value=conv_result)):
        name, tracks, info = await cog._resolve_metadata(downloader, url, mock_controller)

    assert "Match options" in name
    assert len(tracks) == 2
    assert info["type"] == "playlist"


@pytest.mark.asyncio
async def test_resolve_metadata_fails_when_link_conversion_disabled(
    cog: MusicDownloaderCommand,
    mock_controller: AsyncMock,
) -> None:
    downloader = MagicMock(spec=MusicDownloader)
    url = "https://open.spotify.com/track/123"

    with patch.object(nameless_config.music_downloader, "link_conversion", False), pytest.raises(UnsupportedUrlError):
        await cog._resolve_metadata(downloader, url, mock_controller)


@pytest.mark.asyncio
async def test_download_handles_no_confident_match_without_unhandled_exception(
    cog: MusicDownloaderCommand,
    mock_controller: AsyncMock,
) -> None:
    ctx = MagicMock()
    ctx.author.id = 123456789
    mock_controller.ctx = ctx

    best_cand_track = _make_dummy_track("id_best", "Best Try Song", "Some Artist")
    cand = RankedCandidate(track=best_cand_track, score=0.55, artist_score=0.5, title_score=0.6, duration_score=0.5)
    exc = NoConfidentMatchError("Best match was below threshold", candidates=[cand])

    with (
        patch("nameless.command.music_downloader.DownloadEmbedController", return_value=mock_controller),
        patch.object(cog, "_resolve_metadata", new=AsyncMock(side_effect=exc)),
    ):
        await cog.download.callback(cog, ctx, query="https://open.spotify.com/track/unknown")

    mock_controller.set_failed.assert_called_once()
    called_msg = mock_controller.set_failed.call_args[0][0]
    assert "Best Try Song" in called_msg
    assert "Some Artist" in called_msg
