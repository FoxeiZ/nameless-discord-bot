# pyright: reportMissingTypeStubs=false, reportUnknownArgumentType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownParameterType=false

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from nameless.command.music_downloader.exceptions import DownloadCommandError, NoTracksFoundError, TrackUnavailableError
from nameless.command.music_downloader.ytdlp.errors import translate_download_error
from nameless.command.music_downloader.ytdlp.options import FlatMode, build_download_options, build_extract_options

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from concurrent.futures import Future

    from nameless.config import NamelessMusicDownloaderConfig

__all__ = ["YtDlpClient"]

_OUTPUT_TEMPLATE: Final[str] = "%(title).100s [%(id)s].%(ext)s"
_MOVE_FILES_HOOK: Final[str] = "MoveFiles"


def _make_ydl(options: dict[str, Any]) -> YoutubeDL:
    # yt-dlp types params as a strict TypedDict; our options are built dynamically
    return YoutubeDL(cast("Any", options))


async def _await_progress(callback: Callable[[float], Awaitable[None]], percent: float) -> None:
    await callback(percent)


def _percent_from(payload: dict[str, Any]) -> float | None:
    status = payload.get("status")
    if status == "finished":
        return 100.0
    if status != "downloading":
        return None

    downloaded = payload.get("downloaded_bytes")
    total = payload.get("total_bytes") or payload.get("total_bytes_estimate")
    if not isinstance(downloaded, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
        return None

    return min(100.0, max(0.0, downloaded / total * 100.0))


class YtDlpClient:
    """Async wrapper around yt-dlp.

    yt-dlp is synchronous and a `YoutubeDL` instance must not be shared, so every
    call creates and closes its own instance inside a worker thread.
    """

    def __init__(
        self,
        config: NamelessMusicDownloaderConfig,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self._config = config
        self._logger = logger or logging.getLogger("MusicDownloaderYtDlp")

    async def extract(
        self,
        url: str,
        *,
        flat: FlatMode,
        noplaylist: bool,
        playlist_limit: int | None = None,
    ) -> dict[str, Any]:
        """Probe a URL without downloading anything."""

        options = build_extract_options(
            self._config,
            flat=flat,
            noplaylist=noplaylist,
            playlist_limit=playlist_limit,
            logger=self._logger,
        )

        def _run() -> dict[str, Any]:
            with _make_ydl(options) as ydl:
                info = cast("dict[str, Any] | None", ydl.extract_info(url, download=False))
            if info is None:
                raise NoTracksFoundError(NoTracksFoundError.default_message)
            return info

        try:
            return await asyncio.to_thread(_run)
        except DownloadError as exc:
            raise translate_download_error(exc) from exc

    async def download(
        self,
        url: str,
        output_dir: Path,
        *,
        on_progress: Callable[[float], Awaitable[None]] | None = None,
    ) -> Path:
        """Download one track and return the final audio file path."""

        loop = asyncio.get_running_loop()
        final_paths: list[str] = []

        def _progress(payload: dict[str, Any]) -> None:
            if on_progress is None:
                return
            percent = _percent_from(payload)
            if percent is None:
                return
            future = asyncio.run_coroutine_threadsafe(_await_progress(on_progress, percent), loop)
            future.add_done_callback(self._log_progress_failure)

        def _postprocessor(payload: dict[str, Any]) -> None:
            if payload.get("status") != "finished" or payload.get("postprocessor") != _MOVE_FILES_HOOK:
                return
            info = payload.get("info_dict")
            if not isinstance(info, dict):
                return
            filepath = cast("dict[str, Any]", info).get("filepath")
            if isinstance(filepath, str) and filepath:
                final_paths.append(filepath)

        options = build_download_options(
            self._config,
            str(output_dir / _OUTPUT_TEMPLATE),
            progress_hook=_progress,
            postprocessor_hook=_postprocessor,
            logger=self._logger,
        )

        def _run() -> None:
            output_dir.mkdir(parents=True, exist_ok=True)
            with _make_ydl(options) as ydl:
                ydl.download([url])

        try:
            await asyncio.to_thread(_run)
        except DownloadError as exc:
            raise translate_download_error(exc) from exc
        except OSError as exc:
            raise DownloadCommandError("Could not write the downloaded file.") from exc

        if not final_paths:
            raise TrackUnavailableError("Download finished but the output file was not reported.")

        final_path = Path(final_paths[-1])
        if not await asyncio.to_thread(final_path.exists):
            raise TrackUnavailableError(f"Download finished but the output file is missing: {final_path.name}")

        return final_path

    def _log_progress_failure(self, future: Future[None]) -> None:
        try:
            future.result()
        except Exception as exc:
            # a broken progress callback must never abort the download
            self._logger.debug("download progress callback failed: %s", exc)
