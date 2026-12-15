from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import aiohttp
import discord
import httpx
from discord import app_commands
from discord.ext import commands
from pyrogram import Client

from nameless.command.music.ui.track_selector import TrackSelector
from nameless.command.music_downloader.enums import StatusState
from nameless.command.music_downloader.exceptions import (
    DownloadCommandError,
    LinkConversionError,
    NoConfidentMatchError,
    UnsupportedUrlError,
)
from nameless.command.music_downloader.helpers import (
    cleanup_download_files,
    package_downloaded_files,
    resolve_collection_flags,
    upload_via_external_provider,
)
from nameless.command.music_downloader.links import convert, get_resolver
from nameless.command.music_downloader.lyrics import get_lyrics
from nameless.command.music_downloader.metadata import (
    TrackMatcher,
    apply_enrichment,
    enrich_from_providers,
    resolve_album,
)
from nameless.command.music_downloader.metadata.innertube import InnerTubeClient
from nameless.command.music_downloader.metadata.itunes import ITunesMetadata
from nameless.command.music_downloader.metadata.musixmatch import MusixMatchMetadata
from nameless.command.music_downloader.tagger import embed_metadata
from nameless.command.music_downloader.ytdlp.client import YtDlpClient
from nameless.command.music_downloader.ytdlp.resolve import (
    search_tracks,
    validate_duration,
    validate_file_size,
)
from nameless.command.music_downloader.ytdlp.search import resolve as resolve_url

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from nameless.command.music_downloader.links.models import LinkMetadata
    from nameless.command.music_downloader.models import TrackMetadata
    from nameless.command.music_downloader.ytdlp.models import YtDlpTrack
    from nameless.config import NamelessConfig
    from nameless.nameless import Nameless


@dataclass(eq=False, repr=False, slots=True)
class Status:
    _total_tracks: int = 0
    _downloaded_tracks: int = 0
    _failed_tracks: int = 0

    _fetching_metadata_state: StatusState = StatusState.NOT_STARTED
    _resolving_tracks_state: StatusState = StatusState.NOT_STARTED
    _downloading_state: StatusState = StatusState.NOT_STARTED
    _download_progress: float = 0.0

    _uploading_state: StatusState = StatusState.NOT_STARTED
    _upload_progress: float = 0.0
    _download_url: str = ""
    _provider: str = "catbox"

    _current_track_title: str = ""
    _current_track_artists: str = ""
    _current_service: str = ""

    _dirty: bool = False

    def _mark_dirty(self) -> None:
        self._dirty = True

    @property
    def provider(self) -> str:
        return self._provider

    @provider.setter
    def provider(self, value: str) -> None:
        if self._provider != value:
            self._provider = value
            self._mark_dirty()

    @property
    def download_url(self) -> str:
        return self._download_url

    @download_url.setter
    def download_url(self, value: str) -> None:
        if self._download_url != value:
            self._download_url = value
            self._mark_dirty()

    @property
    def current_track_title(self) -> str:
        return self._current_track_title

    @current_track_title.setter
    def current_track_title(self, value: str) -> None:
        if self._current_track_title != value:
            self._current_track_title = value
            self._mark_dirty()

    @property
    def current_track_artists(self) -> str:
        return self._current_track_artists

    @current_track_artists.setter
    def current_track_artists(self, value: str) -> None:
        if self._current_track_artists != value:
            self._current_track_artists = value
            self._mark_dirty()

    @property
    def current_service(self) -> str:
        return self._current_service

    @current_service.setter
    def current_service(self, value: str) -> None:
        if self._current_service != value:
            self._current_service = value
            self._mark_dirty()

    def _update_progress(self, state_attr: str, progress_attr: str, progress: float) -> None:
        state = getattr(self, state_attr)
        new_state = state
        new_progress = progress

        if state != StatusState.STARTED and progress > 0.0:
            new_state = StatusState.STARTED
        if progress >= 100.0:
            if state_attr != "_downloading_state":
                new_state = StatusState.COMPLETED
            new_progress = 100.0

        if state != new_state or getattr(self, progress_attr) != new_progress:
            setattr(self, state_attr, new_state)
            setattr(self, progress_attr, new_progress)
            self._mark_dirty()

    @property
    def total_tracks(self) -> int:
        return self._total_tracks

    @total_tracks.setter
    def total_tracks(self, value: int) -> None:
        if self._total_tracks != value:
            self._total_tracks = value
            self._mark_dirty()

    @property
    def downloaded_tracks(self) -> int:
        return self._downloaded_tracks

    @downloaded_tracks.setter
    def downloaded_tracks(self, value: int) -> None:
        if self._downloaded_tracks != value:
            self._downloaded_tracks = value
            self._mark_dirty()

    @property
    def failed_tracks(self) -> int:
        return self._failed_tracks

    @failed_tracks.setter
    def failed_tracks(self, value: int) -> None:
        if self._failed_tracks != value:
            self._failed_tracks = value
            self._mark_dirty()

    @property
    def fetching_metadata_state(self) -> StatusState:
        return self._fetching_metadata_state

    @fetching_metadata_state.setter
    def fetching_metadata_state(self, value: StatusState) -> None:
        if self._fetching_metadata_state != value:
            self._fetching_metadata_state = value
            self._mark_dirty()

    @property
    def resolving_tracks_state(self) -> StatusState:
        return self._resolving_tracks_state

    @resolving_tracks_state.setter
    def resolving_tracks_state(self, value: StatusState) -> None:
        if self._resolving_tracks_state != value:
            self._resolving_tracks_state = value
            self._mark_dirty()

    @property
    def downloading_state(self) -> StatusState:
        return self._downloading_state

    @downloading_state.setter
    def downloading_state(self, value: StatusState) -> None:
        if self._downloading_state != value:
            self._downloading_state = value
            self._mark_dirty()

    @property
    def download_progress(self) -> float:
        return self._download_progress

    @download_progress.setter
    def download_progress(self, value: float) -> None:
        self._update_progress("_downloading_state", "_download_progress", value)

    @property
    def uploading_state(self) -> StatusState:
        return self._uploading_state

    @uploading_state.setter
    def uploading_state(self, value: StatusState) -> None:
        if self._uploading_state != value:
            self._uploading_state = value
            self._mark_dirty()

    @property
    def upload_progress(self) -> float:
        return self._upload_progress

    @upload_progress.setter
    def upload_progress(self, value: float) -> None:
        self._update_progress("_uploading_state", "_upload_progress", value)

    def build_upload_progress_line(self) -> str:
        provider_names = {
            "catbox": "Catbox",
            "litterbox": "Litterbox",
            "uguu": "Uguu",
            "rokket": "Rokket",
            "telegram": "Telegram",
        }
        name = provider_names.get(self._provider, "Uploader")

        if self._uploading_state == StatusState.STARTED:
            return f"Uploading to {name}: {self._upload_progress:.1f}%"
        elif self._uploading_state == StatusState.COMPLETED:
            if self._download_url:
                urls = self._download_url.split("\n")
                if len(urls) > 1:
                    links = [f"[Link {i}]({url})" for i, url in enumerate(urls, 1)]
                    return f"Download links ({name}): " + ", ".join(links)
                return f"Download link ({name}): [Click here to download]({self._download_url})"
            return "Upload completed."
        else:
            return ""

    def build_lines(self) -> list[str]:
        lines: list[str] = []

        if self._fetching_metadata_state == StatusState.STARTED:
            lines.append("Fetching metadata...")
        elif self._fetching_metadata_state == StatusState.COMPLETED:
            lines.append("Metadata fetched.")

        if self._resolving_tracks_state == StatusState.STARTED:
            lines.append("Resolving tracks...")
        elif self._resolving_tracks_state == StatusState.COMPLETED:
            lines.append("Tracks resolved.")

        if self._downloading_state == StatusState.STARTED:
            service_label = f" via `{self._current_service.upper()}`" if self._current_service else ""
            if self._current_track_title:
                lines.append(
                    f"Downloading: **{self._current_track_title}** - {self._current_track_artists}{service_label}"
                )
            lines.append(f"Progress: {self._downloaded_tracks}/{self._total_tracks} ({self._download_progress:.1f}%)")
        elif self._downloading_state == StatusState.COMPLETED:
            lines.append(f"Download completed: {self._downloaded_tracks} succeeded, {self._failed_tracks} failed.")

        upload_line = self.build_upload_progress_line()
        if upload_line:
            lines.append(upload_line)

        return lines


embed_controller_var: ContextVar[DownloadEmbedController | None] = ContextVar("embed_controller", default=None)


class DownloadEmbedController:
    def __init__(self, ctx: commands.Context[Nameless], title: str | None = None, provider: str = "catbox"):
        self.ctx = ctx
        self.title = title
        self.message: discord.Message | None = None
        self.status = Status()
        self.status.provider = provider
        self._update_lock = asyncio.Lock()
        self._last_download_update = 0.0
        self._last_update_time = 0.0

    def _build_embed(self) -> discord.Embed:
        lines: list[str] = self.status.build_lines()

        return discord.Embed(
            title=self.title or f"Total Tracks: {self.status.total_tracks}",
            description="\n".join(lines) if lines else "Preparing...",
            color=discord.Color.blue(),
        )

    async def _flush_status(self, force: bool = False) -> None:
        if not force and time.time() - self._last_update_time < 1.0:
            return

        if not self.message or not self.status._dirty:
            return

        async with self._update_lock:
            if not self.message or not self.status._dirty:
                return

            self.status._dirty = False
            await self.message.edit(embed=self._build_embed())
            self._last_update_time = time.time()

    async def _auto_flush(self, interval: float) -> None:
        if interval <= 0:
            return
        try:
            while True:
                await asyncio.sleep(interval)
                await self._flush_status()
        except asyncio.CancelledError:
            return

    async def update_title(self, title: str) -> None:
        self.title = title
        if self.message:
            await self.message.edit(embed=self._build_embed())

    @contextlib.asynccontextmanager
    async def status_context(
        self,
        *,
        auto_flush: bool = False,
        interval: float = 2.0,
    ) -> AsyncGenerator[Status, None]:
        task: asyncio.Task[None] | None = None
        if auto_flush:
            task = asyncio.create_task(self._auto_flush(interval))
        try:
            yield self.status
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await self._flush_status(force=True)

    async def set_download_progress(self, pct: float, force: bool = False) -> None:
        self.status.download_progress = pct
        now = time.time()
        if force or pct >= 100.0 or now - self._last_download_update >= 3.0:
            self._last_download_update = now
            await self._flush_status(force=force or pct >= 100.0)

    async def send_initial(self) -> None:
        self.message = await self.ctx.send(embed=self._build_embed())

    async def set_failed(self, error_message: str) -> None:
        if self.message:
            await self.message.edit(content=error_message, embed=None)
        else:
            await self.ctx.send(content=error_message)


@dataclass(eq=False, repr=False, slots=True)
class DownloadTrackOption:
    metadata: TrackMetadata
    title: str
    author: str
    length: int | None

    @classmethod
    def from_metadata(cls, metadata: TrackMetadata) -> DownloadTrackOption:
        return cls(
            metadata=metadata,
            title=metadata["title"],
            author=metadata["artists"],
            length=metadata["duration_ms"] or None,
        )


class MusicDownloaderCommand(commands.Cog):
    def __init__(self, bot: Nameless):
        self.bot = bot
        self.logger = logging.getLogger("MusicDownloaderCommand")
        self._download_root = Path("Downloads")
        self._session: aiohttp.ClientSession | None = None
        self._metadata_http: httpx.AsyncClient | None = None
        self._innertube_client: InnerTubeClient | None = None
        self._itunes_metadata: ITunesMetadata | None = None
        self._musixmatch_metadata: MusixMatchMetadata | None = None
        self._metadata_matcher = TrackMatcher()

        self.config: NamelessConfig = bot.config

        tg_config = self.config.telegram
        self._tg_client = None
        if tg_config and tg_config.enabled and tg_config.api_id and tg_config.api_hash and tg_config.bot_token:
            self._tg_client = Client(
                name="namelessMusic",
                api_id=tg_config.api_id,
                api_hash=tg_config.api_hash,
                bot_token=tg_config.bot_token,
                plugins=None,
                workdir="Downloads",
                in_memory=True,
                no_updates=True,
            )

    async def cog_load(self) -> None:
        if self._tg_client is not None:
            await self._tg_client.start()
            self.logger.info("Telegram uploader client started.")

    async def cog_unload(self) -> None:
        if self._tg_client is not None:
            await self._tg_client.stop()
            self.logger.info("Telegram uploader client stopped.")
        await self.close_metadata_client()

    async def close_metadata_client(self) -> None:
        if self._metadata_http is not None and not self._metadata_http.is_closed:
            await self._metadata_http.aclose()

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    @property
    def metadata_http(self) -> httpx.AsyncClient:
        if self._metadata_http is None or self._metadata_http.is_closed:
            self._metadata_http = httpx.AsyncClient(http2=True)
            self._innertube_client = None
            self._itunes_metadata = None
            self._musixmatch_metadata = None
        return self._metadata_http

    @property
    def innertube_client(self) -> InnerTubeClient:
        if self._innertube_client is None:
            self._innertube_client = InnerTubeClient(self.metadata_http)
        return self._innertube_client

    @property
    def itunes_metadata(self) -> ITunesMetadata:
        if self._itunes_metadata is None:
            self._itunes_metadata = ITunesMetadata(self.metadata_http)
        return self._itunes_metadata

    @property
    def musixmatch_metadata(self) -> MusixMatchMetadata:
        if self._musixmatch_metadata is None:
            self._musixmatch_metadata = MusixMatchMetadata(self.metadata_http)
        return self._musixmatch_metadata

    def _get_output_dir(self, ctx: commands.Context[Nameless]) -> Path:
        return self._download_root / str(ctx.author.id)

    @staticmethod
    def _link_to_track_metadata(track: YtDlpTrack, meta: LinkMetadata) -> TrackMetadata:
        artists_str = ", ".join(meta.artists) if meta.artists else track.artist
        album_artist = meta.artists[0] if meta.artists else track.artist
        return {
            "id": track.video_id,
            "title": meta.title or track.title,
            "artists": artists_str,
            "album": meta.album or "",
            "album_artist": album_artist,
            "cover_url": meta.cover_url or track.thumbnail_url,
            "isrc": meta.isrc or "",
            "duration_ms": meta.duration_ms or track.duration_ms,
            "service": "ytdlp",
            "external_links": {"webpage": track.webpage_url},
        }

    async def _resolve_metadata(
        self,
        controller: DownloadEmbedController,
        query: str,
    ) -> tuple[str, list[TrackMetadata], dict[str, str]]:
        try:
            # third-party link conversion (spotify, deezer, tidal, apple music)
            resolver = get_resolver(query)
            if resolver is not None:
                if not self.config.music_downloader.links.link_conversion:
                    raise UnsupportedUrlError("Link conversion is currently disabled.")

                service_name = getattr(resolver, "source", None) or "streaming"
                await controller.update_title(f"Resolving {service_name.capitalize()} link...")

                async with controller.status_context(auto_flush=True, interval=2.0) as status:
                    status.fetching_metadata_state = StatusState.STARTED

                resolved = await resolver.resolve(query)
                if resolved is None or not resolved.tracks:
                    raise LinkConversionError(f"Failed to extract metadata from link: {query}")

                ytdlp_client = YtDlpClient(self.config.music_downloader)

                if resolved.is_collection:
                    collection_name = resolved.collection_title or "Collection"
                    max_items = self.config.music_downloader.limits.max_playlist_items
                    items_to_convert = resolved.tracks[:max_items]
                    tracks_meta: list[TrackMetadata] = []

                    for idx, meta in enumerate(items_to_convert, start=1):
                        await controller.update_title(f"Converting collection ({idx}/{len(items_to_convert)})...")
                        try:
                            conv = await convert(meta, ytdlp_client, self.config.music_downloader)
                            target_track = conv.track or (conv.candidates[0].track if conv.candidates else None)
                            if target_track is not None:
                                tracks_meta.append(self._link_to_track_metadata(target_track, meta))
                        except NoConfidentMatchError as err:
                            self.logger.warning("No confident match for collection track '%s': %s", meta.title, err)
                        except Exception as err:
                            self.logger.warning("Error converting collection track '%s': %s", meta.title, err)

                    if not tracks_meta:
                        raise NoConfidentMatchError(f"No tracks in {collection_name} could be matched on YouTube.")

                    async with controller.status_context() as status:
                        status.total_tracks = len(tracks_meta)
                        status.fetching_metadata_state = StatusState.COMPLETED

                    info = {"type": "album", "service": "ytdlp"}
                    return collection_name, tracks_meta, info

                meta = resolved.tracks[0]
                await controller.update_title(f"Matching {meta.title} on YouTube...")
                conv = await convert(meta, ytdlp_client, self.config.music_downloader)

                if conv.requires_choice:
                    tracks_meta = [self._link_to_track_metadata(c.track, meta) for c in conv.candidates]
                    collection_name = f"Match options: {meta.title}"
                    info = {"type": "playlist", "service": "ytdlp"}
                    async with controller.status_context() as status:
                        status.total_tracks = len(tracks_meta)
                        status.fetching_metadata_state = StatusState.COMPLETED
                    return collection_name, tracks_meta, info

                if conv.track is None:
                    raise NoConfidentMatchError(f"No confident match found for '{meta.title}'.")

                track = self._link_to_track_metadata(conv.track, meta)
                async with controller.status_context() as status:
                    status.total_tracks = 1
                    status.fetching_metadata_state = StatusState.COMPLETED
                return track["title"], [track], {"type": "track", "service": "ytdlp"}

            # direct URL or text query, resolved entirely through yt-dlp
            async with controller.status_context(auto_flush=True, interval=2.0) as status:
                status.fetching_metadata_state = StatusState.STARTED

                ytdlp_client = YtDlpClient(self.config.music_downloader)
                is_url = query.startswith(("http://", "https://"))

                if is_url:
                    collection = await resolve_url(
                        ytdlp_client,
                        query,
                        max_items=max(1, self.config.music_downloader.limits.max_playlist_items),
                    )
                    tracks = [candidate.to_track_metadata() for candidate in collection.tracks]
                    collection_name = collection.title
                    info = {
                        "type": "playlist" if collection.is_playlist else "track",
                        "service": "ytdlp",
                    }
                else:
                    tracks = await search_tracks(ytdlp_client, query, self.config.music_downloader)
                    collection_name = f"Search: {query}"
                    info = {"type": "playlist", "service": "ytdlp"}

                status.total_tracks = len(tracks)
                status.fetching_metadata_state = StatusState.COMPLETED

            return collection_name, tracks, info
        except (NoConfidentMatchError, LinkConversionError, UnsupportedUrlError):
            raise
        except Exception as exc:
            self.logger.error("Metadata fetch failed.", exc_info=exc)
            await controller.set_failed("Failed to resolve the provided URL.")
            raise DownloadCommandError("Failed to resolve the provided URL.") from exc

    async def _enrich_track(self, track: TrackMetadata, ytdlp_client: YtDlpClient) -> None:
        metadata_config = self.config.music_downloader.metadata
        timeout = metadata_config.enrich_timeout
        if not track.get("id"):
            return

        try:
            async with asyncio.timeout(timeout):
                album_info = await resolve_album(
                    track["id"],
                    client=self.innertube_client,
                    extractor=ytdlp_client,
                    timeout=timeout,
                )
                if album_info is not None:
                    apply_enrichment(track, album_info)

                provider_info = await enrich_from_providers(
                    track,
                    enabled=metadata_config.enrich_metadata,
                    providers=[self.itunes_metadata, self.musixmatch_metadata],
                    matcher=self._metadata_matcher,
                    timeout=timeout,
                )
                if provider_info is not None:
                    apply_enrichment(track, provider_info)
        except TimeoutError:
            self.logger.debug("Metadata enrichment timed out for '%s'", track["title"])
        except Exception as exc:
            self.logger.debug("Metadata enrichment failed for '%s': %s", track["title"], exc)

    async def _select_tracks(
        self,
        ctx: commands.Context[Nameless],
        tracks: list[TrackMetadata],
    ) -> list[TrackMetadata]:
        selection_items = [DownloadTrackOption.from_metadata(track) for track in tracks]
        selected_items = await TrackSelector.select_tracks(
            ctx,
            selection_items,
            title="Only the first 25 tracks are available for selection." if len(selection_items) > 25 else None,
        )
        return [item.metadata for item in selected_items] if selected_items else []

    async def _run_download(
        self,
        selected_tracks: list[TrackMetadata],
        collection_name: str,
        info: dict[str, str],
        is_album: bool,
        is_playlist: bool,
        controller: DownloadEmbedController,
        fetch_lyrics: bool = True,
    ) -> list[TrackMetadata]:
        await controller.update_title("Downloading tracks...")
        async with controller.status_context() as status:
            status.downloading_state = StatusState.STARTED
            status.download_progress = 0.0
            status.total_tracks = len(selected_tracks)

        failed_tracks: list[TrackMetadata] = []
        downloaded = 0
        failed = 0

        ytdlp_client = YtDlpClient(self.config.music_downloader)
        output_dir = self._get_output_dir(controller.ctx)

        for track in selected_tracks:
            async with controller.status_context() as status:
                status.downloaded_tracks = downloaded
                status.failed_tracks = failed
                status.downloading_state = StatusState.STARTED
                status.download_progress = 0.0
                status.current_track_title = track["title"]
                status.current_track_artists = track["artists"]
                status.current_service = "ytdlp"

            try:
                validate_duration(track, self.config.music_downloader.limits.max_duration_seconds)

                url = track.get("external_links", {}).get("webpage") or track.get("id") or ""
                if not url.startswith("http"):
                    url = f"https://www.youtube.com/watch?v={url}"

                async def _on_progress(percent: float) -> None:
                    await controller.set_download_progress(percent)

                self.logger.info("Downloading track '%s' via yt-dlp", track["title"])
                downloaded_path = await ytdlp_client.download(url, output_dir, on_progress=_on_progress)

                await validate_file_size(downloaded_path, self.config.music_downloader.limits.max_file_size_mb)

                await self._enrich_track(track, ytdlp_client)

                if fetch_lyrics:
                    await self._attach_lyrics(track)

                await asyncio.to_thread(embed_metadata, str(downloaded_path), track)
                downloaded += 1
                await controller.set_download_progress(100.0, force=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.logger.warning("yt-dlp download failed for track '%s': %s", track["title"], exc)
                failed_tracks.append(track)
                failed += 1

        async with controller.status_context() as status:
            status.downloaded_tracks = downloaded
            status.failed_tracks = failed
            status.downloading_state = StatusState.COMPLETED
            status.download_progress = 100.0

        return failed_tracks

    async def _attach_lyrics(self, track: TrackMetadata) -> None:
        """Fetch lyrics for a track, never failing the download when they are unavailable."""
        if track.get("lyrics"):
            return

        try:
            spotify_id = track.get("spotify_id") or (
                track.get("id") if track.get("service") in ("spoti", "spotify") else None
            )
            lyrics = await asyncio.to_thread(
                get_lyrics,
                track["title"],
                track["artists"],
                spotify_id=spotify_id,
                video_id=track.get("id"),
            )
        except Exception as exc:
            self.logger.debug("Lyrics lookup failed for '%s': %s", track["title"], exc)
            return

        if lyrics:
            track["lyrics"] = lyrics
            track["lyrics_lrc"] = lyrics

    @commands.hybrid_command(name="download", aliases=["dl"])
    @app_commands.describe(
        query="The music URL or search query",
        upload_to="The upload provider to use (catbox, litterbox, uguu, rokket, telegram)",
        lyrics="Whether to fetch and embed lyrics in metadata",
    )
    async def download(
        self,
        ctx: commands.Context[Nameless],
        *,
        query: str,
        upload_to: Literal["catbox", "litterbox", "uguu", "rokket", "telegram"] = "telegram",
        lyrics: bool = True,
    ) -> None:
        if not query:
            raise DownloadCommandError("URL is required.")

        output_dir = self._get_output_dir(ctx)

        controller = DownloadEmbedController(ctx, title="Checking tracks...", provider=upload_to)
        await controller.send_initial()

        try:
            collection_name, tracks, info = await self._resolve_metadata(controller, query)
        except NoConfidentMatchError as exc:
            msg = f'{exc}\nTry searching directly: `/download query:"{query}"`'
            if exc.candidates:
                top_cand = exc.candidates[0]
                cand_track = getattr(top_cand, "track", None)
                if cand_track:
                    msg = (
                        f"No confident match found. Best candidate was '{cand_track.title}' by {cand_track.artist}.\n"
                        f'Try searching directly: `/download query:"{cand_track.title} {cand_track.artist}"`'
                    )
            await controller.set_failed(msg)
            return
        except DownloadCommandError as exc:
            await controller.set_failed(str(exc))
            return

        if not tracks:
            await controller.set_failed("No tracks found for the provided URL.")
            return

        selected_tracks = await self._select_tracks(ctx, tracks)

        if not selected_tracks:
            await controller.set_failed("No tracks selected.")
            return

        is_album, is_playlist = resolve_collection_flags(info)
        failed_tracks = await self._run_download(
            selected_tracks,
            collection_name,
            info,
            is_album,
            is_playlist,
            controller,
            fetch_lyrics=lyrics,
        )

        failed_count = len(failed_tracks)
        success_count = len(selected_tracks) - failed_count
        async with controller.status_context() as status:
            status.downloaded_tracks = success_count
            status.failed_tracks = failed_count
            status.download_progress = 100.0

        zip_if_multiple = upload_to != "telegram"
        upload_paths, is_zip = await package_downloaded_files(output_dir, ctx, controller, zip_if_multiple)

        title = ("Uploading album..." if is_album else "Uploading playlist...") if is_zip else "Uploading track..."
        await controller.update_title(title)

        try:
            await upload_via_external_provider(
                self.session,
                self._tg_client,
                upload_paths,
                controller,
                upload_to,
                tracks=selected_tracks,
                chat_id=self.config.telegram.chat_id,
            )
            await controller.update_title("Completed")

        except Exception as exc:
            self.logger.exception("Failed to prepare upload.")
            await controller.set_failed(f"Upload failed: {exc}")
            return
        finally:
            await cleanup_download_files(output_dir, upload_paths, is_zip)


REQUIRES_FULL_RESTART = True


async def setup(bot: Nameless) -> None:
    await bot.add_cog(MusicDownloaderCommand(bot))
    logging.info("%s added!", __name__)


async def teardown(bot: Nameless) -> None:
    cog = bot.get_cog("MusicDownloaderCommand")
    if isinstance(cog, MusicDownloaderCommand):
        if cog._session:
            await cog._session.close()
        await cog.close_metadata_client()
    await bot.remove_cog(MusicDownloaderCommand.__cog_name__)
    logging.warning("%s removed!", __name__)
