from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.music_downloader import MusicDownloaderCommand
from nameless.command.music_downloader.exceptions import DownloadCommandError
from nameless.command.music_downloader.metadata import AlbumInfo
from nameless.command.music_downloader.ytdlp.models import YtDlpTrack
from nameless.command.music_downloader.ytdlp.resolve import (
    search_tracks,
    validate_duration,
    validate_file_size,
)
from nameless.config import (
    NamelessDownloaderLimitsConfig,
    NamelessDownloaderMetadataConfig,
    NamelessMusicDownloaderConfig,
    nameless_config,
)
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from pathlib import Path


def _track(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "abc123",
        "title": "Test Track",
        "artists": "Test Artist",
        "album": "",
        "album_artist": "Test Artist",
        "cover_url": "",
        "isrc": "",
        "duration_ms": 200_000,
        "service": "ytdlp",
        "external_links": {"webpage": "https://www.youtube.com/watch?v=abc123"},
    }
    base.update(overrides)
    return base


def _yt_track(video_id: str = "abc123") -> YtDlpTrack:
    return YtDlpTrack(
        video_id=video_id,
        webpage_url=f"https://www.youtube.com/watch?v={video_id}",
        title="Test Track",
        artist="Test Artist",
        uploader="Test Artist",
        duration_ms=200_000,
        thumbnail_url="",
        is_live=False,
    )


class TestValidateDuration:
    def test_accepts_track_within_limit(self) -> None:
        validate_duration(_track(duration_ms=60_000), 3600)  # type: ignore[arg-type]

    def test_rejects_track_over_limit(self) -> None:
        with pytest.raises(DownloadCommandError, match="exceeds the 1 minute limit"):
            validate_duration(_track(duration_ms=120_000), 60)  # type: ignore[arg-type]

    def test_zero_limit_disables_the_check(self) -> None:
        validate_duration(_track(duration_ms=10_000_000), 0)  # type: ignore[arg-type]

    def test_unknown_duration_is_allowed(self) -> None:
        validate_duration(_track(duration_ms=0), 60)  # type: ignore[arg-type]


class TestValidateFileSize:
    @pytest.mark.asyncio
    async def test_accepts_file_within_limit(self, tmp_path: Path) -> None:
        target = tmp_path / "small.flac"
        target.write_bytes(b"x" * 1024)
        await validate_file_size(target, 1)

    @pytest.mark.asyncio
    async def test_rejects_file_over_limit(self, tmp_path: Path) -> None:
        target = tmp_path / "big.flac"
        target.write_bytes(b"x" * (2 * 1024 * 1024))
        with pytest.raises(DownloadCommandError, match="exceeds the 1MB limit"):
            await validate_file_size(target, 1)

    @pytest.mark.asyncio
    async def test_zero_limit_disables_the_check(self, tmp_path: Path) -> None:
        target = tmp_path / "any.flac"
        target.write_bytes(b"x" * 1024)
        await validate_file_size(target, 0)


class TestSearchTracks:
    @pytest.mark.asyncio
    async def test_returns_normalized_metadata(self) -> None:
        client = MagicMock()
        config = NamelessMusicDownloaderConfig()

        with patch(
            "nameless.command.music_downloader.ytdlp.resolve.search",
            new=AsyncMock(return_value=[_yt_track()]),
        ):
            tracks = await search_tracks(cast("object", client), "test query", config)  # type: ignore[arg-type]

        assert len(tracks) == 1
        assert tracks[0]["title"] == "Test Track"
        assert tracks[0].get("service") == "ytdlp"

    @pytest.mark.asyncio
    async def test_rejects_empty_query(self) -> None:
        client = MagicMock()
        config = NamelessMusicDownloaderConfig()
        with pytest.raises(DownloadCommandError, match="empty"):
            await search_tracks(cast("object", client), "   ", config)  # type: ignore[arg-type]


class TestRunDownload:
    @pytest.fixture
    def cog(self) -> MusicDownloaderCommand:
        bot = cast("Nameless", MagicMock(spec=Nameless))
        bot.config = nameless_config
        instance = MusicDownloaderCommand(bot)
        return instance

    @pytest.fixture
    def controller(self) -> MagicMock:
        controller = MagicMock()
        controller.ctx = MagicMock()
        controller.ctx.author.id = 42
        controller.update_title = AsyncMock()
        controller.set_download_progress = AsyncMock()
        controller.set_failed = AsyncMock()
        controller.status_context = MagicMock(return_value=_async_cm(MagicMock()))
        return controller

    @pytest.mark.asyncio
    async def test_successful_download_embeds_metadata(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        downloaded = tmp_path / "Test Track [abc123].opus"
        downloaded.write_bytes(b"audio")

        with (
            patch.object(cog, "_get_output_dir", return_value=tmp_path),
            patch.object(cog, "_enrich_track", new=AsyncMock()),
            patch(
                "nameless.command.music_downloader.YtDlpClient.download",
                new=AsyncMock(return_value=downloaded),
            ) as mock_download,
            patch("nameless.command.music_downloader.embed_metadata") as mock_embed,
        ):
            failed = await cog._run_download(
                [_track()],  # type: ignore[list-item]
                "collection",
                {"type": "track", "service": "ytdlp"},
                False,
                False,
                controller,
                fetch_lyrics=False,
            )

        assert failed == []
        mock_download.assert_awaited_once()
        # progress callback is forwarded under the correct keyword name
        assert mock_download.await_args is not None
        assert "on_progress" in mock_download.await_args.kwargs
        mock_embed.assert_called_once()

    @pytest.mark.asyncio
    async def test_failed_download_is_reported_not_raised(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        with (
            patch.object(cog, "_get_output_dir", return_value=tmp_path),
            patch(
                "nameless.command.music_downloader.YtDlpClient.download",
                new=AsyncMock(side_effect=DownloadCommandError("network down")),
            ),
        ):
            failed = await cog._run_download(
                [_track()],  # type: ignore[list-item]
                "collection",
                {"type": "track", "service": "ytdlp"},
                False,
                False,
                controller,
                fetch_lyrics=False,
            )

        assert len(failed) == 1
        assert failed[0]["title"] == "Test Track"

    @pytest.mark.asyncio
    async def test_duration_limit_rejects_before_download(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        config = NamelessMusicDownloaderConfig(limits=NamelessDownloaderLimitsConfig(max_duration_seconds=1))
        original = cog.config.music_downloader
        cog.config.music_downloader = config

        try:
            with (
                patch.object(cog, "_get_output_dir", return_value=tmp_path),
                patch(
                    "nameless.command.music_downloader.YtDlpClient.download",
                    new=AsyncMock(),
                ) as mock_download,
            ):
                failed = await cog._run_download(
                    [_track(duration_ms=10_000_000)],  # type: ignore[list-item]
                    "collection",
                    {"type": "track", "service": "ytdlp"},
                    False,
                    False,
                    controller,
                    fetch_lyrics=False,
                )
        finally:
            cog.config.music_downloader = original

        assert len(failed) == 1
        mock_download.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_lyrics_attached_when_enabled(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        downloaded = tmp_path / "track.opus"
        downloaded.write_bytes(b"audio")
        track = _track()

        with (
            patch.object(cog, "_get_output_dir", return_value=tmp_path),
            patch.object(cog, "_enrich_track", new=AsyncMock()),
            patch(
                "nameless.command.music_downloader.YtDlpClient.download",
                new=AsyncMock(return_value=downloaded),
            ),
            patch("nameless.command.music_downloader.embed_metadata"),
            patch("nameless.command.music_downloader.get_lyrics", return_value="[00:01.00] la"),
        ):
            failed = await cog._run_download(
                [track],  # type: ignore[list-item]
                "collection",
                {"type": "track", "service": "ytdlp"},
                False,
                False,
                controller,
                fetch_lyrics=True,
            )

        assert failed == []
        assert track["lyrics"] == "[00:01.00] la"

    @pytest.mark.asyncio
    async def test_lyrics_failure_does_not_fail_download(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        downloaded = tmp_path / "track.opus"
        downloaded.write_bytes(b"audio")

        with (
            patch.object(cog, "_get_output_dir", return_value=tmp_path),
            patch.object(cog, "_enrich_track", new=AsyncMock()),
            patch(
                "nameless.command.music_downloader.YtDlpClient.download",
                new=AsyncMock(return_value=downloaded),
            ),
            patch("nameless.command.music_downloader.embed_metadata"),
            patch("nameless.command.music_downloader.get_lyrics", side_effect=RuntimeError("boom")),
        ):
            failed = await cog._run_download(
                [_track()],  # type: ignore[list-item]
                "collection",
                {"type": "track", "service": "ytdlp"},
                False,
                False,
                controller,
                fetch_lyrics=True,
            )

        assert failed == []

    @pytest.mark.asyncio
    async def test_cancellation_propagates(
        self,
        cog: MusicDownloaderCommand,
        controller: MagicMock,
        tmp_path: Path,
    ) -> None:
        with (
            patch.object(cog, "_get_output_dir", return_value=tmp_path),
            patch(
                "nameless.command.music_downloader.YtDlpClient.download",
                new=AsyncMock(side_effect=asyncio.CancelledError),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await cog._run_download(
                [_track()],  # type: ignore[list-item]
                "collection",
                {"type": "track", "service": "ytdlp"},
                False,
                False,
                controller,
                fetch_lyrics=False,
            )


class TestEnrichTrack:
    @pytest.fixture
    def cog(self) -> MusicDownloaderCommand:
        bot = cast("Nameless", MagicMock(spec=Nameless))
        bot.config = nameless_config
        return MusicDownloaderCommand(bot)

    @pytest.mark.asyncio
    async def test_applies_album_enrichment_and_never_raises_on_timeout(self, cog: MusicDownloaderCommand) -> None:
        track = _track(album="", album_artist="", isrc="")
        album = AlbumInfo(album="Kakeashi", album_artist="SEE", release_year="2025", track_number="02")

        try:
            with (
                patch(
                    "nameless.command.music_downloader.resolve_album",
                    new=AsyncMock(return_value=album),
                ) as mock_resolve,
                patch(
                    "nameless.command.music_downloader.enrich_from_providers",
                    new=AsyncMock(return_value=None),
                ),
            ):
                await cog._enrich_track(track, MagicMock())  # type: ignore[arg-type]
        finally:
            await cog.close_metadata_client()

        assert track["album"] == "Kakeashi"
        assert track["album_artist"] == "SEE"
        assert track["release_date"] == "2025"
        assert track["track_number"] == 2
        assert mock_resolve.await_args is not None
        assert mock_resolve.await_args.kwargs["timeout"] == cog.config.music_downloader.metadata.enrich_timeout

    @pytest.mark.asyncio
    async def test_applies_provider_enrichment_when_enabled(self, cog: MusicDownloaderCommand) -> None:
        track = _track(genre="", isrc="")
        enriched = AlbumInfo(genre="R&B/Soul", isrc="USUG11904206")
        config = NamelessMusicDownloaderConfig(
            metadata=NamelessDownloaderMetadataConfig(enrich_metadata=True, enrich_timeout=7)
        )
        original = cog.config.music_downloader
        cog.config.music_downloader = config

        try:
            with (
                patch(
                    "nameless.command.music_downloader.resolve_album",
                    new=AsyncMock(return_value=None),
                ),
                patch(
                    "nameless.command.music_downloader.enrich_from_providers",
                    new=AsyncMock(return_value=enriched),
                ) as mock_enrich,
            ):
                await cog._enrich_track(track, MagicMock())  # type: ignore[arg-type]
        finally:
            cog.config.music_downloader = original
            await cog.close_metadata_client()

        assert track["genre"] == "R&B/Soul"
        assert track["isrc"] == "USUG11904206"
        assert mock_enrich.await_args is not None
        assert mock_enrich.await_args.kwargs["enabled"] is True
        assert mock_enrich.await_args.kwargs["timeout"] == 7

    @pytest.mark.asyncio
    async def test_provider_failure_does_not_fail_download(self, cog: MusicDownloaderCommand) -> None:
        track = _track()

        try:
            with (
                patch(
                    "nameless.command.music_downloader.resolve_album",
                    new=AsyncMock(return_value=None),
                ),
                patch(
                    "nameless.command.music_downloader.enrich_from_providers",
                    new=AsyncMock(side_effect=RuntimeError("provider down")),
                ),
            ):
                await cog._enrich_track(track, MagicMock())  # type: ignore[arg-type]
        finally:
            await cog.close_metadata_client()

        assert track["title"] == "Test Track"

    @pytest.mark.asyncio
    async def test_metadata_clients_are_reused_per_cog(self, cog: MusicDownloaderCommand) -> None:
        try:
            assert cog.metadata_http is cog.metadata_http
            assert cog.innertube_client is cog.innertube_client
            assert cog.itunes_metadata is cog.itunes_metadata
            assert cog.musixmatch_metadata is cog.musixmatch_metadata
        finally:
            await cog.close_metadata_client()


def _async_cm(value: object) -> MagicMock:
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=value)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm
