from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.command.music_downloader.ytdlp.search import resolve, search
from nameless.config import NamelessMusicDownloaderConfig

if TYPE_CHECKING:
    from pathlib import Path

# short, long-lived public video; keeps the live download cheap
_SAMPLE_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


@pytest.mark.anyio
async def test_live_search_returns_sparse_entries(run_ytdlp: None) -> None:
    client = YtDlpClient(NamelessMusicDownloaderConfig())

    tracks = await search(client, "yt-dlp test", 3)

    assert tracks
    assert all(track.video_id for track in tracks)
    assert all(track.webpage_url for track in tracks)
    assert all(track.duration_ms >= 0 for track in tracks)


@pytest.mark.anyio
async def test_live_resolve_single_video(run_ytdlp: None) -> None:
    client = YtDlpClient(NamelessMusicDownloaderConfig())

    collection = await resolve(client, _SAMPLE_URL, max_items=10)

    assert collection.is_playlist is False
    assert len(collection.tracks) == 1
    assert collection.tracks[0].video_id == "jNQXAC9IVRw"


@pytest.mark.anyio
async def test_live_download_reports_opus_file(run_ytdlp: None, requires_ffmpeg: None, tmp_path: Path) -> None:
    client = YtDlpClient(NamelessMusicDownloaderConfig(audio_format="opus"))
    progress: list[float] = []

    async def on_progress(percent: float) -> None:
        progress.append(percent)

    path = await client.download(_SAMPLE_URL, tmp_path, on_progress=on_progress)

    assert path.exists()
    assert path.parent == tmp_path
    assert path.suffix == ".opus"
    assert path.stat().st_size > 0
    assert progress
