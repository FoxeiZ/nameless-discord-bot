from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, ClassVar

import pytest
from nameless.command.music_downloader.exceptions import (
    NoTracksFoundError,
    TrackPrivateError,
    TrackUnavailableError,
    UnsupportedUrlError,
)
from nameless.command.music_downloader.ytdlp import client as client_module
from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.config import NamelessMusicDownloaderConfig
from yt_dlp.utils import DownloadError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

_instances: list[FakeYoutubeDL] = []


class FakeYoutubeDL:
    handler: ClassVar[Callable[[FakeYoutubeDL], None] | None] = None
    extract_result: ClassVar[object] = None

    def __init__(self, params: object) -> None:
        self.params: dict[str, Any] = params  # type: ignore[assignment]
        self.downloaded_urls: list[str] = []
        _instances.append(self)

    def __enter__(self) -> FakeYoutubeDL:
        return self

    def __exit__(self, *args: object) -> bool:
        return False

    def download(self, urls: list[str]) -> None:
        self.downloaded_urls.extend(urls)
        handler = FakeYoutubeDL.handler
        if callable(handler):
            handler(self)

    def extract_info(self, url: str, download: bool = False) -> object:
        result = FakeYoutubeDL.extract_result
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def fake_ydl(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[FakeYoutubeDL]]:
    _instances.clear()
    FakeYoutubeDL.handler = None
    FakeYoutubeDL.extract_result = None
    monkeypatch.setattr(client_module, "YoutubeDL", FakeYoutubeDL)
    yield FakeYoutubeDL
    _instances.clear()


def _client() -> YtDlpClient:
    return YtDlpClient(NamelessMusicDownloaderConfig())


@pytest.mark.anyio
async def test_download_returns_path_from_move_files_hook(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    target = tmp_path / "track.opus"
    target.write_bytes(b"audio")
    decoy = tmp_path / "decoy.opus"
    decoy.write_bytes(b"audio")

    def handler(ydl: FakeYoutubeDL) -> None:
        postprocessor_hook = ydl.params["postprocessor_hooks"][0]
        postprocessor_hook({"status": "started", "postprocessor": "MoveFiles", "info_dict": {"filepath": str(decoy)}})
        postprocessor_hook(
            {"status": "finished", "postprocessor": "FFmpegExtractAudio", "info_dict": {"filepath": str(decoy)}}
        )
        postprocessor_hook({"status": "finished", "postprocessor": "MoveFiles", "info_dict": {"filepath": str(target)}})

    FakeYoutubeDL.handler = handler

    result = await _client().download("https://example.com/watch?v=abc", tmp_path)

    assert result == target


@pytest.mark.anyio
async def test_download_uses_one_instance_per_operation(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    target = tmp_path / "track.opus"
    target.write_bytes(b"audio")

    def handler(ydl: FakeYoutubeDL) -> None:
        postprocessor_hook = ydl.params["postprocessor_hooks"][0]
        postprocessor_hook({"status": "finished", "postprocessor": "MoveFiles", "info_dict": {"filepath": str(target)}})

    FakeYoutubeDL.handler = handler
    client = _client()

    await asyncio.gather(
        client.download("https://example.com/a", tmp_path),
        client.download("https://example.com/b", tmp_path),
    )

    assert len(_instances) == 2
    assert _instances[0] is not _instances[1]


@pytest.mark.anyio
async def test_download_forwards_progress(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    target = tmp_path / "track.opus"
    target.write_bytes(b"audio")
    seen: list[float] = []

    def handler(ydl: FakeYoutubeDL) -> None:
        progress_hook = ydl.params["progress_hooks"][0]
        progress_hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 200})
        progress_hook({"status": "downloading", "downloaded_bytes": 10, "total_bytes_estimate": 40})
        progress_hook({"status": "downloading", "downloaded_bytes": 5})
        postprocessor_hook = ydl.params["postprocessor_hooks"][0]
        postprocessor_hook({"status": "finished", "postprocessor": "MoveFiles", "info_dict": {"filepath": str(target)}})

    FakeYoutubeDL.handler = handler

    async def on_progress(percent: float) -> None:
        seen.append(percent)

    await _client().download("https://example.com/a", tmp_path, on_progress=on_progress)
    await asyncio.sleep(0)

    assert seen == [25.0, 25.0]


@pytest.mark.anyio
async def test_download_translates_download_error(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    def handler(ydl: FakeYoutubeDL) -> None:
        raise DownloadError("ERROR: Private video. Sign in if you've been granted access")

    FakeYoutubeDL.handler = handler

    with pytest.raises(TrackPrivateError):
        await _client().download("https://example.com/a", tmp_path)


@pytest.mark.anyio
async def test_download_rejects_unreported_output(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    FakeYoutubeDL.handler = lambda _ydl: None

    with pytest.raises(TrackUnavailableError, match="not reported"):
        await _client().download("https://example.com/a", tmp_path)


@pytest.mark.anyio
async def test_download_rejects_missing_output_file(fake_ydl: type[FakeYoutubeDL], tmp_path: Path) -> None:
    missing = tmp_path / "gone.opus"

    def handler(ydl: FakeYoutubeDL) -> None:
        postprocessor_hook = ydl.params["postprocessor_hooks"][0]
        payload = {"status": "finished", "postprocessor": "MoveFiles", "info_dict": {"filepath": str(missing)}}
        postprocessor_hook(payload)

    FakeYoutubeDL.handler = handler

    with pytest.raises(TrackUnavailableError, match="missing"):
        await _client().download("https://example.com/a", tmp_path)


@pytest.mark.anyio
async def test_extract_returns_mapping(fake_ydl: type[FakeYoutubeDL]) -> None:
    FakeYoutubeDL.extract_result = {"id": "abc", "title": "Track"}

    info = await _client().extract("https://example.com/a", flat=True, noplaylist=True)

    assert info == {"id": "abc", "title": "Track"}


@pytest.mark.anyio
async def test_extract_raises_when_nothing_found(fake_ydl: type[FakeYoutubeDL]) -> None:
    FakeYoutubeDL.extract_result = None

    with pytest.raises(NoTracksFoundError):
        await _client().extract("https://example.com/a", flat=True, noplaylist=True)


@pytest.mark.anyio
async def test_extract_translates_download_error(fake_ydl: type[FakeYoutubeDL]) -> None:
    FakeYoutubeDL.extract_result = DownloadError("ERROR: Unsupported URL: https://example.com/x")

    with pytest.raises(UnsupportedUrlError):
        await _client().extract("https://example.com/x", flat=True, noplaylist=True)
