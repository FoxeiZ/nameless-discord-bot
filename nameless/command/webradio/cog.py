from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import logging
import time
from collections import deque
from typing import TYPE_CHECKING, Any, Literal, cast, final, override

import discord
import pomice
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown

from nameless.command.music.exceptions import AutoplayPopulateError
from nameless.command.music.player import CustomPlayer
from nameless.command.music.ui.embeds import create_info_embed
from nameless.command.webradio.auth import ControlPermissionResult, SessionUser
from nameless.command.webradio.controller import execute_player_control_action
from nameless.command.webradio.events import RadioTrackInfo
from nameless.command.webradio.hub import WebRadioHubRegistry
from nameless.command.webradio.playlist_fallback import (
    load_tracks_with_playlist_fallback,
    resolve_urls_to_pomice_tracks,
)
from nameless.command.webradio.server import (
    LIVE_STATION_DISPLAY_NAME,
    ControlActionError,
    OAuthRuntimeSettings,
    WebRadioHttpServer,
)
from nameless.command.webradio.ws_receiver import WebRadioWsReceiver
from nameless.config import ensure_webradio_session_secret, ensure_webradio_ws_secret
from nameless.db import WebRadioRepository, db

if TYPE_CHECKING:
    from nameless.command.music.player_manager import PlayerManager
    from nameless.db.models.webradio import WebRadioSettings
    from nameless.nameless import Nameless

logger = logging.getLogger("nameless.webradio.cog")

__all__ = ["REQUIRES_FULL_RESTART", "WebRadioCog", "setup", "teardown"]

REQUIRES_FULL_RESTART = True


def _track_to_info(track: Any, *, chapter_title: str | None = None) -> RadioTrackInfo:
    if isinstance(track, str):
        return RadioTrackInfo(title=track, author="Recommendation", identifier=track)

    raw_info = getattr(track, "info", None)
    source_name = "unknown"
    artwork_url: str | None = getattr(track, "thumbnail", None)
    if isinstance(raw_info, dict):
        info_dict = cast("dict[str, object]", raw_info)
        raw_source = info_dict.get("sourceName")
        if isinstance(raw_source, str) and raw_source:
            source_name = raw_source
        if artwork_url is None:
            raw_art = info_dict.get("artworkUrl")
            if isinstance(raw_art, str) and raw_art:
                artwork_url = raw_art

    if source_name == "unknown":
        track_type = getattr(track, "track_type", None)
        source_name = str(getattr(track_type, "value", "unknown"))

    return RadioTrackInfo(
        title=str(getattr(track, "title", None) or "Unknown"),
        author=str(getattr(track, "author", None) or "Unknown"),
        identifier=str(getattr(track, "identifier", None) or ""),
        uri=getattr(track, "uri", None),
        artwork_url=artwork_url,
        length_ms=max(0, int(getattr(track, "length", 0) or 0)),
        is_stream=bool(getattr(track, "is_stream", False)),
        source_name=source_name,
        chapter_title=chapter_title,
    )


@app_commands.guild_only()
@final
class WebRadioCog(commands.GroupCog, name="webradio", group_name="radio"):
    def __init__(self, bot: Nameless, *, start_servers: bool = True) -> None:
        self.bot = bot
        self.config = bot.config.webradio
        self._start_servers = start_servers
        ws_secret = ensure_webradio_ws_secret(self.config)
        ensure_webradio_session_secret(self.config)

        self.registry = WebRadioHubRegistry(
            max_listeners_per_guild=self.config.max_listeners_per_guild,
            on_listener_change=self._handle_stream_listener_change,
        )
        self.ws_receiver = WebRadioWsReceiver(self.registry, ws_secret=ws_secret)
        self.http_server = WebRadioHttpServer(
            self.registry,
            token_validator=self._validate_token,
            public_validator=self._is_public_access_allowed,
            station_guild_resolver=self._resolve_station_guild_id,
            stations_provider=self._list_public_stations,
            discovery_enabled=self.config.discovery_enabled,
            max_sse_clients_per_guild=self.config.max_sse_clients_per_guild,
            oauth_settings_provider=self._get_oauth_runtime_settings,
            permission_checker=self._check_control_permission,
            control_handler=self._handle_control_action,
        )
        self._token_cache: dict[int, tuple[bool, str]] = {}
        self._visibility_cache: dict[int, tuple[bool, bool, str | None]] = {}
        self._control_cache: dict[int, tuple[str, int | None]] = {}
        self._lifecycle_locks: dict[int, asyncio.Lock] = {}
        self._status_message_lock = asyncio.Lock()
        self._station_status_message: discord.Message | None = None
        self._last_station_reseed_at: float = 0.0
        self._station_manual_disconnect: bool = False
        self._station_reconnect_task: asyncio.Task[None] | None = None
        self._station_pending_urls: deque[str] = deque()
        self._station_topup_task: asyncio.Task[None] | None = None

    def _get_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._lifecycle_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._lifecycle_locks[guild_id] = lock
        return lock

    async def _ensure_station_db_row(self, repo: WebRadioRepository) -> None:
        station = self.config.station
        if not (self.config.enabled and station.enabled and station.guild_id > 0):
            return
        row = await repo.get_by_guild_id(station.guild_id)
        if row is None:
            row = await repo.set_enabled(station.guild_id, True)
            if station.public:
                row = await repo.set_public(station.guild_id, True)
                if station.discoverable:
                    row = await repo.set_discoverable(station.guild_id, True)
        else:
            if not row.enabled:
                row = await repo.set_enabled(station.guild_id, True)
            if not self.config.restore_public_stations:
                row = await repo.set_public(station.guild_id, station.public)
                if station.public:
                    await repo.set_discoverable(station.guild_id, station.discoverable)

    def _cache_settings(self, row: WebRadioSettings) -> None:
        self._token_cache[row.guild_id] = (row.enabled, row.listen_token)
        self._visibility_cache[row.guild_id] = (
            row.is_public,
            row.is_discoverable,
            row.station_status_mode,
        )
        self._control_cache[row.guild_id] = (row.control_mode, row.dj_role_id)

    async def _hydrate_token_cache(self) -> None:
        try:
            async with db.get_session_context() as session:
                repo = WebRadioRepository(session)
                if not self.config.restore_public_stations:
                    station = self.config.station
                    exclude = (station.guild_id,) if (station.enabled and station.guild_id > 0) else ()
                    await repo.reset_all_public_flags(exclude_guild_ids=exclude)
                await self._ensure_station_db_row(repo)
                rows = await repo.list_enabled()
                for row in rows:
                    self._cache_settings(row)
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                logger.debug("Database not initialized; skipping WebRadio token cache warmup")
                return
            raise

    @override
    async def cog_load(self) -> None:
        await self._hydrate_token_cache()
        if self._start_servers:
            await self.ws_receiver.start(host=self.config.ws_host, port=self.config.ws_port)
            await self.http_server.start(host=self.config.host, port=self.config.port)

    async def shutdown(self) -> None:
        if self._station_reconnect_task is not None and not self._station_reconnect_task.done():
            self._station_reconnect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._station_reconnect_task
        self._station_reconnect_task = None
        if self._station_topup_task is not None and not self._station_topup_task.done():
            self._station_topup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._station_topup_task
        self._station_topup_task = None
        self._station_pending_urls.clear()
        await self.http_server.stop()
        await self.ws_receiver.stop()
        await self.registry.close_all()

    @override
    async def cog_unload(self) -> None:
        await self.shutdown()

    async def _ensure_guild_cache(self, guild_id: int) -> bool:
        if guild_id in self._token_cache:
            return True
        try:
            async with db.get_session_context(commit=False) as session:
                row = await WebRadioRepository(session).get_by_guild_id(guild_id)
                if row is None:
                    return False
                self._cache_settings(row)
                return True
        except RuntimeError:
            return False

    async def _validate_token(self, guild_id: int, token: str) -> bool:
        if not await self._ensure_guild_cache(guild_id):
            return False
        cached = self._token_cache.get(guild_id)
        if cached is None:
            return False
        is_enabled, expected_token = cached
        return is_enabled and hmac.compare_digest(token, expected_token)

    async def _is_public_access_allowed(self, guild_id: int) -> bool:
        await self._ensure_guild_cache(guild_id)
        return self.is_guild_public(guild_id)

    def _get_oauth_runtime_settings(self) -> OAuthRuntimeSettings:
        oauth = self.config.oauth
        bot_user = getattr(self.bot, "user", None)
        client_id = oauth.client_id.strip() or (str(bot_user.id) if bot_user is not None else "")
        session_secret = ensure_webradio_session_secret(self.config)
        return OAuthRuntimeSettings(
            client_id=client_id,
            client_secret=oauth.client_secret.strip(),
            session_secret=session_secret,
            redirect_uri=oauth.redirect_uri.strip(),
            default_origin=self._build_origin(),
            public_base_url=self.config.public_base_url.strip(),
            session_ttl_seconds=oauth.session_ttl_seconds,
            action_cooldown_seconds=oauth.action_cooldown_seconds,
        )

    async def _check_control_permission(self, guild_id: int, user: SessionUser | None) -> ControlPermissionResult:
        await self._ensure_guild_cache(guild_id)
        control_mode, dj_role_id = self.get_control_settings(guild_id)
        guild = self.bot.get_guild(guild_id)
        dj_role = guild.get_role(dj_role_id) if (guild is not None and dj_role_id is not None) else None
        dj_role_name = dj_role.name if dj_role is not None else None

        if control_mode == "off":
            return ControlPermissionResult(
                False, control_mode, dj_role_id, dj_role_name, "Web controller is disabled for this server."
            )
        if user is None:
            return ControlPermissionResult(
                False, control_mode, dj_role_id, dj_role_name, "Sign in with Discord to use server playback controls."
            )
        if guild is None:
            return ControlPermissionResult(False, control_mode, dj_role_id, dj_role_name, "Server unavailable.")

        member = guild.get_member(user.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(user.user_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None
        if member is None:
            return ControlPermissionResult(
                False, control_mode, dj_role_id, dj_role_name, "You must be a member of this Discord server."
            )

        is_owner = await self.bot.is_owner(member)
        perms = member.guild_permissions
        if is_owner or perms.administrator or perms.manage_guild:
            return ControlPermissionResult(True, control_mode, dj_role_id, dj_role_name, "")

        if control_mode == "members":
            return ControlPermissionResult(True, control_mode, dj_role_id, dj_role_name, "")

        if dj_role_id is not None and member.get_role(dj_role_id) is not None:
            return ControlPermissionResult(True, control_mode, dj_role_id, dj_role_name, "")

        role_hint = f"@{dj_role_name}" if dj_role_name else "Configured DJ role"
        return ControlPermissionResult(
            False,
            control_mode,
            dj_role_id,
            dj_role_name,
            f"{role_hint} or Manage Server permission required.",
        )

    async def _handle_control_action(
        self,
        guild_id: int,
        user: SessionUser,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.is_guild_enabled(guild_id):
            raise ControlActionError(409, "WebRadio is disabled for this server.")

        guild = self.bot.get_guild(guild_id)
        member = guild.get_member(user.user_id) if guild is not None else None
        if guild is not None and member is None:
            try:
                member = await guild.fetch_member(user.user_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                member = None

        async with self._get_lock(guild_id):
            player = self._get_guild_player(guild_id)
            if player is None or not getattr(player, "is_connected", False):
                raise ControlActionError(409, "Bot is not connected to a voice channel.")

            event_name, extra = await execute_player_control_action(
                player,
                member,
                body,
                dl_config=self.bot.config.music_downloader,
            )
            position_override = extra.get("position_ms")
            self.sync_player_state(
                player,
                event_name=event_name,
                position_override_ms=position_override if isinstance(position_override, int) else None,
            )
            try:
                await player.update_now_playing_embed(user=member)
            except Exception as exc:
                logger.debug("Failed to refresh Discord now-playing embed on guild %s: %s", guild_id, exc)
            if self.is_station_guild(guild_id):
                await self.update_station_status_message(player)
            await self._persist_snapshot_safely(player)

        hub = self.registry.get_hub(guild_id)
        action_name = str(body.get("action", "")).strip().lower()
        return {
            "ok": True,
            "action": action_name,
            "state": hub.state.to_payload(),
            **extra,
        }

    def _resolve_station_guild_id(self) -> int | None:
        station = self.config.station
        if not (self.config.enabled and station.enabled and station.guild_id > 0):
            return None
        return station.guild_id

    def _list_public_stations(self) -> list[dict[str, Any]]:
        candidate_ids = set(self._visibility_cache.keys()) | set(self._token_cache.keys())
        station_guild_id = self._resolve_station_guild_id()
        if station_guild_id is not None:
            candidate_ids.add(station_guild_id)

        entries: list[dict[str, Any]] = []
        for guild_id in candidate_ids:
            if not (
                self.is_guild_enabled(guild_id)
                and self.is_guild_public(guild_id)
                and self.is_guild_discoverable(guild_id)
            ):
                continue

            is_station = self.is_station_guild(guild_id)
            hub = self.registry.find_hub(guild_id)
            guild = self.bot.get_guild(guild_id)
            if is_station:
                guild_name = LIVE_STATION_DISPLAY_NAME
            else:
                hub_name = hub.state.guild_name if hub is not None else ""
                if hub_name and hub_name != "Discord Voice":
                    guild_name = hub_name
                elif guild is not None:
                    guild_name = guild.name
                else:
                    guild_name = f"Server {guild_id}"

            track_info = hub.state.now_playing if hub is not None else None
            now_playing = track_info.to_dict() if track_info is not None else None
            listener_count = hub.listener_count if hub is not None else 0
            connected = hub.state.connected if hub is not None else False
            paused = hub.state.paused if hub is not None else False

            if now_playing is None:
                status = "idle"
            elif paused and listener_count == 0:
                status = "standby"
            elif paused:
                status = "paused"
            else:
                status = "live"

            entries.append(
                {
                    "guild_id": str(guild_id),
                    "guild_name": guild_name,
                    "is_station": is_station,
                    "player_url": "/live" if is_station else f"/public/{guild_id}",
                    "stream_url": "/live/stream" if is_station else f"/public/{guild_id}/stream",
                    "listener_count": listener_count,
                    "connected": connected,
                    "paused": paused,
                    "status": status,
                    "now_playing": now_playing,
                }
            )

        entries.sort(
            key=lambda item: (
                not bool(item["is_station"]),
                -int(item["listener_count"]),
                str(item["guild_name"]).lower(),
                int(item["guild_id"]),
            )
        )
        return entries

    def is_guild_enabled(self, guild_id: int) -> bool:
        cached = self._token_cache.get(guild_id)
        return bool(cached and cached[0])

    def get_stream_listener_count(self, guild_id: int) -> int:
        hub = self.registry.find_hub(guild_id)
        return hub.listener_count if hub is not None else 0

    def is_station_guild(self, guild_id: int) -> bool:
        station = self.config.station
        return bool(self.config.enabled and station.enabled and station.guild_id == guild_id)

    def is_guild_public(self, guild_id: int) -> bool:
        if not self.is_guild_enabled(guild_id):
            return False
        cached = self._visibility_cache.get(guild_id)
        if cached is not None:
            return cached[0]
        if self.is_station_guild(guild_id):
            return self.config.station.public
        return False

    def is_guild_discoverable(self, guild_id: int) -> bool:
        if not self.is_guild_public(guild_id):
            return False
        cached = self._visibility_cache.get(guild_id)
        if cached is not None:
            return cached[1]
        if self.is_station_guild(guild_id):
            return self.config.station.discoverable
        return False

    def get_station_status_mode(self, guild_id: int) -> str:
        cached = self._visibility_cache.get(guild_id)
        if cached is not None and cached[2] is not None:
            return cached[2]
        return self.config.station.status_mode

    def get_control_settings(self, guild_id: int) -> tuple[str, int | None]:
        return self._control_cache.get(guild_id, ("off", None))

    def get_idle_pause_delay_seconds(self) -> int:
        return max(0, int(self.config.station.idle_pause_delay_seconds))

    def get_stale_refresh_seconds(self) -> int:
        return max(0, int(self.config.station.stale_refresh_seconds))

    def _get_guild_player(self, guild_id: int) -> CustomPlayer | None:
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return None
        vc = getattr(guild, "voice_client", None)
        if isinstance(vc, CustomPlayer) and not getattr(vc, "_is_destroying", False):
            return vc
        return None

    async def _persist_snapshot_safely(self, player: CustomPlayer) -> None:
        if getattr(self.bot, "is_shutting_down", False) is True:
            return
        try:
            music_cog = self.bot.get_cog("music")
        except AttributeError:
            music_cog = None
        player_manager = getattr(music_cog, "player_manager", None)
        persist_fn = getattr(player_manager, "persist_player_snapshot", None)
        if callable(persist_fn):
            try:
                await cast("Any", persist_fn(player))
            except Exception as exc:
                logger.warning("Failed to persist snapshot for guild %s: %s", player.guild.id, exc)

    async def _handle_stream_listener_change(self, guild_id: int, previous: int, current: int) -> None:
        player = self._get_guild_player(guild_id)
        if player is None:
            return

        if previous == 0 and current > 0:
            player.cancel_idle_pause_timer()
            player.cancel_disconnect_timer()
            if player._auto_paused_by_empty_vc and player.is_paused:
                await self.wake_player(player, reason="web_listener")
            elif player.current is None:
                await self.resume_idle_station_if_needed(player)
            else:
                self.sync_player_state(player, event_name="state")
                if self.is_station_guild(guild_id):
                    await self.update_station_status_message(player)
        elif previous > 0 and current == 0:
            await self.schedule_idle_pause(player)
            if self.is_station_guild(guild_id):
                await self.update_station_status_message(player)

    async def schedule_idle_pause(self, player: CustomPlayer) -> None:
        if player._is_destroying or player.get_effective_listener_count() > 0:
            return
        player.start_disconnect_timer()
        delay = self.get_idle_pause_delay_seconds()
        if delay <= 0:
            await self.pause_for_empty_audience(player)
        else:
            player.start_idle_pause_timer(delay, lambda: self.pause_for_empty_audience(player))

    async def pause_for_empty_audience(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or player._is_destroying:
            return
        async with self._get_lock(guild.id):
            if player._is_destroying or player.get_effective_listener_count() > 0:
                return
            if not (player.is_auto_pause_enabled and player.is_playing and not player.is_paused):
                return
            await player.set_pause(True)
            player._auto_paused_by_empty_vc = True
            player._idle_paused_at = time.monotonic()
            if self.is_station_guild(guild.id):
                await self.update_station_status_message(player)
            else:
                embed = create_info_embed(
                    "Auto-Paused",
                    "Playback has been auto-paused because no voice or WebRadio listeners remain. "
                    "It will resume when someone listens.",
                )
                await player.send_to_trigger_channel(embed=embed, make_controller=False)
                await self._persist_snapshot_safely(player)

    async def _refresh_or_advance_track(
        self,
        player: CustomPlayer,
        *,
        track: pomice.Track,
        position_ms: int,
    ) -> bool:
        query = getattr(track, "uri", None) or getattr(track, "identifier", None) or getattr(track, "title", None)
        if not isinstance(query, str) or not query.strip():
            return False

        was_autoplay = player.is_current_track_autoplay
        requester = getattr(track, "requester", None)
        fresh_track: pomice.Track | None = None
        try:
            # bypass track_info_cache so expired YouTube CDN signatures are re-resolved
            results = await player.get_tracks(query)
            if isinstance(results, pomice.Playlist):
                fresh_track = results.tracks[0] if results.tracks else None
            elif results:
                fresh_track = results[0]
        except Exception as exc:
            logger.warning("Failed to refresh stale track %r in guild %s: %s", query, player.guild.id, exc)

        if fresh_track is not None:
            fresh_track.requester = requester
            try:
                await player.play(fresh_track, start=max(0, position_ms))
                player._is_current_track_autoplay = was_autoplay
                if player.is_paused:
                    await player.set_pause(False)
                return True
            except Exception as exc:
                logger.warning("Failed to restart refreshed track %r in guild %s: %s", query, player.guild.id, exc)

        try:
            await player.do_next()
            if player.is_paused:
                await player.set_pause(False)
            return player.current is not None
        except AutoplayPopulateError:
            if self.is_station_guild(player.guild.id):
                return await self.reseed_station(player, allow_idle_sleep=False)
            return False
        except Exception as exc:
            logger.warning("Failed to advance track after stale refresh in guild %s: %s", player.guild.id, exc)
            return False

    async def wake_player(self, player: CustomPlayer, *, reason: str) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or player._is_destroying:
            return
        player.cancel_idle_pause_timer()
        player.cancel_disconnect_timer()

        async with self._get_lock(guild.id):
            if player._is_destroying or not (player._auto_paused_by_empty_vc and player.is_paused):
                return

            paused_at = player._idle_paused_at
            slept_seconds = (time.monotonic() - paused_at) if paused_at is not None else 0.0
            player._auto_paused_by_empty_vc = False
            player._idle_paused_at = None
            player._last_wake_at = time.monotonic()

            stale_limit = self.get_stale_refresh_seconds()
            if player.current is not None and stale_limit > 0 and slept_seconds >= stale_limit:
                await self._refresh_or_advance_track(
                    player,
                    track=player.current,
                    position_ms=int(getattr(player, "position", 0) or 0),
                )
            else:
                await player.set_pause(False)

            if self.is_station_guild(guild.id):
                await self.update_station_status_message(player)
            else:
                message = (
                    "Playback has resumed because a WebRadio listener connected."
                    if reason == "web_listener"
                    else "Playback has resumed because a user joined the voice channel."
                )
                await player.send_to_trigger_channel(embed=create_info_embed("Resumed", message), make_controller=False)
                await self._persist_snapshot_safely(player)

    async def resume_idle_station_if_needed(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or player._is_destroying:
            return
        async with self._get_lock(guild.id):
            if player._is_destroying or player.get_effective_listener_count() == 0:
                return
            if player.current is not None:
                return
            if not player.queue.is_empty:
                try:
                    await player.do_next()
                except AutoplayPopulateError:
                    if self.is_station_guild(guild.id):
                        await self.reseed_station(player, allow_idle_sleep=False)
                else:
                    if player.current is not None and player.is_paused:
                        await player.set_pause(False)
                    self.sync_player_state(player, event_name="nowplaying")
                    if self.is_station_guild(guild.id):
                        await self.update_station_status_message(player)
                return
            if self.is_station_guild(guild.id):
                await self.reseed_station(player, allow_idle_sleep=False)
                return
            self.sync_player_state(player, event_name="state")

    async def recover_stale_track_exception(self, player: CustomPlayer, track: pomice.Track) -> bool:
        guild = getattr(player, "guild", None)
        if guild is None or player._retrying_stale_wake:
            return False
        last_wake = player._last_wake_at
        if last_wake is None or (time.monotonic() - last_wake) > 15.0:
            return False

        player._last_wake_at = None
        player._retrying_stale_wake = True
        try:
            async with self._get_lock(guild.id):
                return await self._refresh_or_advance_track(
                    player,
                    track=track,
                    position_ms=int(getattr(player, "position", 0) or 0),
                )
        finally:
            player._retrying_stale_wake = False

    async def _start_station_batch(
        self,
        player: CustomPlayer,
        tracks: list[pomice.Track],
        *,
        allow_idle_sleep: bool,
    ) -> None:
        bot_user = self.bot.user
        for item in tracks:
            if bot_user is not None:
                item.requester = bot_user

        first_track, *queued_tracks = tracks
        for item in queued_tracks:
            player.queue.put(item)

        player._is_current_track_autoplay = False
        await player.play(first_track)
        if allow_idle_sleep and player.get_effective_listener_count() == 0:
            await player.set_pause(True)
            player._auto_paused_by_empty_vc = True
            player._idle_paused_at = time.monotonic()

        self.sync_player_state(player, event_name="nowplaying")
        await self.update_station_status_message(player)

    async def seed_station_player(self, player: CustomPlayer, *, allow_idle_sleep: bool) -> bool:
        station = self.config.station
        query = station.seed_query.strip()
        if not query:
            self.sync_player_state(player, event_name="state")
            await self.update_station_status_message(player)
            return False

        try:
            tracks, remaining_urls = await load_tracks_with_playlist_fallback(
                player,
                query,
                config=self.bot.config.music_downloader,
                batch_limit=15,
                max_extract=500,
                shuffle_fallback=station.shuffle_seed,
            )
        except Exception as exc:
            logger.warning("Failed to load 24/7 station seed query %r: %s", query, exc)
            self.sync_player_state(player, event_name="state")
            await self.update_station_status_message(player)
            return False

        if not tracks:
            logger.warning("24/7 station seed query %r returned no tracks", query)
            self.sync_player_state(player, event_name="state")
            await self.update_station_status_message(player)
            return False

        self._station_pending_urls = deque(remaining_urls)
        await self._start_station_batch(player, tracks, allow_idle_sleep=allow_idle_sleep)
        return True

    def _schedule_station_topup(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_station_guild(guild.id):
            return
        if not self._station_pending_urls or len(player.queue) >= 5:
            return
        if getattr(self.bot, "is_shutting_down", False) is True:
            return
        if self._station_topup_task is not None and not self._station_topup_task.done():
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._station_topup_task = asyncio.create_task(
            self._run_station_topup(guild.id),
            name=f"webradio_station_topup_{guild.id}",
        )

    async def _run_station_topup(self, guild_id: int) -> None:
        try:
            player = self._get_guild_player(guild_id)
            if player is None or not self._station_pending_urls:
                return
            batch = [self._station_pending_urls.popleft() for _ in range(min(10, len(self._station_pending_urls)))]
            resolved = await resolve_urls_to_pomice_tracks(player, batch)
            if not resolved:
                return
            async with self._get_lock(guild_id):
                live_player = self._get_guild_player(guild_id)
                if live_player is None:
                    return
                bot_user = self.bot.user
                for item in resolved:
                    if bot_user is not None:
                        item.requester = bot_user
                    live_player.queue.put(item)
                self.sync_player_state(live_player, event_name="queue")
                await self.update_station_status_message(live_player)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Failed to top up 24/7 station queue on guild %s: %s", guild_id, exc)
        finally:
            if self._station_topup_task is asyncio.current_task():
                self._station_topup_task = None

    async def reseed_station(self, player: CustomPlayer, *, allow_idle_sleep: bool = False) -> bool:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_station_guild(guild.id):
            return False
        if self._station_pending_urls:
            batch = [self._station_pending_urls.popleft() for _ in range(min(15, len(self._station_pending_urls)))]
            resolved = await resolve_urls_to_pomice_tracks(player, batch)
            if resolved:
                await self._start_station_batch(player, resolved, allow_idle_sleep=allow_idle_sleep)
                return True
        now = time.monotonic()
        if (now - self._last_station_reseed_at) < 15.0:
            return False
        self._last_station_reseed_at = now
        return await self.seed_station_player(player, allow_idle_sleep=allow_idle_sleep)

    async def handle_station_queue_exhausted(self, player: CustomPlayer) -> bool:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_station_guild(guild.id):
            return False
        return await self.reseed_station(
            player,
            allow_idle_sleep=(player.get_effective_listener_count() == 0),
        )

    def _build_station_status_embed(self, player: CustomPlayer) -> discord.Embed:
        guild = player.guild
        effective = player.get_effective_listener_count()
        vc_humans = player.get_vc_human_count()
        web_listeners = player.get_web_listener_count()
        is_paused = getattr(player, "_paused", None) is True or player.is_paused
        sleeping = is_paused and effective == 0
        status_label = "Standby (0 listeners)" if sleeping else ("Paused" if is_paused else "Live")

        embed = discord.Embed(
            title=f"{guild.name} Radio Station",
            color=discord.Color.dark_teal() if sleeping else discord.Color.teal(),
        )
        current = player.current
        if current is not None:
            track_title = escape_markdown(current.title or "Unknown")
            track_author = escape_markdown(current.author or "Unknown")
            np_value = f"**{track_title}**\n{track_author}"
        else:
            np_value = "No track loaded"

        embed.add_field(name="Status", value=status_label, inline=True)
        embed.add_field(name="Listeners", value=f"{effective} ({vc_humans} VC, {web_listeners} Web)", inline=True)
        embed.add_field(name="Now Playing", value=np_value, inline=False)

        next_track = player.queue[0] if not player.queue.is_empty else None
        if next_track is not None:
            next_value = escape_markdown(next_track.title or "Unknown")
        elif player.is_autoplay_enabled:
            next_value = "YouTube Autoplay"
        else:
            next_value = "Queue empty"
        embed.add_field(name="Up Next", value=next_value, inline=True)

        if self.is_guild_public(guild.id):
            web_url, stream_url = self._build_public_urls(guild.id)
            embed.add_field(name="Listen", value=f"[Web Player]({web_url}) | `{stream_url}`", inline=False)
        return embed

    async def update_station_status_message(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_station_guild(guild.id):
            return
        if self.get_station_status_mode(guild.id) != "single_message":
            return
        text_channel_id = self.config.station.text_channel_id
        if text_channel_id <= 0:
            return
        channel = guild.get_channel(text_channel_id)
        if channel is None or not isinstance(channel, discord.abc.Messageable):
            return

        async with self._status_message_lock:
            embed = self._build_station_status_embed(player)
            if self._station_status_message is not None:
                try:
                    await self._station_status_message.edit(embed=embed)
                    return
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    self._station_status_message = None

            try:
                self._station_status_message = await channel.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("Failed to send station status message in guild %s: %s", guild.id, exc)

    async def ensure_station_started(self, player_manager: PlayerManager) -> bool:
        station = self.config.station
        if not (self.config.enabled and station.enabled and station.guild_id > 0 and station.channel_id > 0):
            return False

        guild = self.bot.get_guild(station.guild_id)
        if guild is None:
            logger.warning("24/7 station guild %s not found; skipping auto-join", station.guild_id)
            return False
        channel = guild.get_channel(station.channel_id)
        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            logger.warning("24/7 station channel %s in guild %s is not a voice channel", station.channel_id, guild.id)
            return False

        try:
            async with db.get_session_context() as session:
                await self._ensure_station_db_row(WebRadioRepository(session))
                row = await WebRadioRepository(session).get_by_guild_id(guild.id)
                if row is not None:
                    self._cache_settings(row)
        except RuntimeError as exc:
            if "not initialized" not in str(exc).lower():
                raise

        self.clear_station_manual_disconnect(guild.id)
        existing = await player_manager.get_player_by_guild_id(guild.id)
        if existing is not None:
            existing.set_auto_disconnect(False)
            existing.set_autoplay(True)
            existing.set_auto_pause(True)
            existing.np_message_allowed = False
            await self.sync_player_filter(existing)
            if existing.current is None and existing.queue.is_empty:
                return await self.seed_station_player(existing, allow_idle_sleep=True)
            if existing.get_effective_listener_count() == 0 and existing.is_playing and not existing.is_paused:
                await existing.set_pause(True)
                existing._auto_paused_by_empty_vc = True
                existing._idle_paused_at = time.monotonic()
            self.sync_player_state(existing, event_name="state")
            await self.update_station_status_message(existing)
            return True

        try:
            connected = await channel.connect(self_deaf=True, cls=CustomPlayer)
        except Exception as exc:
            logger.warning("Failed to connect 24/7 station to channel %s: %s", channel.id, exc)
            return False

        player = cast("CustomPlayer", guild.voice_client or connected)
        player_manager._apply_player_defaults(player)
        await player_manager._apply_guild_settings(player)
        player.set_auto_disconnect(False)
        player.set_autoplay(True)
        player.set_auto_pause(True)
        player.np_message_allowed = False
        if station.text_channel_id > 0:
            text_ch = guild.get_channel(station.text_channel_id)
            if isinstance(text_ch, discord.abc.Messageable):
                player.trigger_channel = text_ch
        await player.wait_until_voice_ready(timeout=5.0)
        await self.sync_player_filter(player)
        return await self.seed_station_player(player, allow_idle_sleep=True)

    def mark_station_manual_disconnect(self, guild_id: int) -> None:
        if not self.is_station_guild(guild_id):
            return
        self._station_manual_disconnect = True
        if self._station_reconnect_task is not None and not self._station_reconnect_task.done():
            self._station_reconnect_task.cancel()
            self._station_reconnect_task = None

    def clear_station_manual_disconnect(self, guild_id: int) -> None:
        if self.is_station_guild(guild_id):
            self._station_manual_disconnect = False

    def schedule_station_reconnect(self, guild_id: int) -> bool:
        if not self.is_station_guild(guild_id):
            return False
        if self._station_manual_disconnect or getattr(self.bot, "is_shutting_down", False) is True:
            return False
        if self._get_guild_player(guild_id) is not None:
            return False
        if self._station_reconnect_task is not None and not self._station_reconnect_task.done():
            return True
        self._station_reconnect_task = asyncio.create_task(
            self._run_station_reconnect(guild_id),
            name=f"webradio_station_reconnect_{guild_id}",
        )
        return True

    async def _run_station_reconnect(self, guild_id: int) -> None:
        delays = (3.0, 8.0, 15.0, 30.0)
        try:
            for attempt, delay in enumerate(delays, start=1):
                await asyncio.sleep(delay)
                if (
                    getattr(self.bot, "is_shutting_down", False) is True
                    or not self.is_station_guild(guild_id)
                    or self._station_manual_disconnect
                    or self._get_guild_player(guild_id) is not None
                ):
                    return
                music_cog = self.bot.get_cog("music")
                player_manager = getattr(music_cog, "player_manager", None)
                if player_manager is None:
                    logger.warning("Cannot reconnect 24/7 station: music cog unavailable")
                    return
                logger.info(
                    "Attempting automatic 24/7 station reconnect in guild %s (attempt %d/%d)",
                    guild_id,
                    attempt,
                    len(delays),
                )
                started = await self.ensure_station_started(player_manager)
                if started or self._get_guild_player(guild_id) is not None:
                    logger.info("Reconnected 24/7 station in guild %s", guild_id)
                    return
            logger.warning("Failed to reconnect 24/7 station in guild %s after %d attempts", guild_id, len(delays))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("24/7 station reconnect task errored on guild %s: %s", guild_id, exc)
        finally:
            if self._station_reconnect_task is asyncio.current_task():
                self._station_reconnect_task = None

    async def handle_player_disconnected(self, guild_id: int) -> None:
        self.clear_guild_state(guild_id)
        if self.is_station_guild(guild_id):
            self._station_status_message = None
            self._station_pending_urls.clear()
            self.schedule_station_reconnect(guild_id)
            return
        if self.config.restore_public_stations:
            return

        was_public = self.is_guild_public(guild_id)
        mode_override = self._visibility_cache.get(guild_id, (False, False, None))[2]
        self._visibility_cache[guild_id] = (False, False, mode_override)
        try:
            async with db.get_session_context() as session:
                await WebRadioRepository(session).reset_public_flags(guild_id)
        except RuntimeError as exc:
            if "not initialized" not in str(exc).lower():
                raise
        if was_public:
            self.registry.disconnect_guild(guild_id)

    async def sync_player_filter(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None:
            return
        await player.set_webradio_enabled(self.is_guild_enabled(guild.id))

    def sync_player_state(
        self,
        player: CustomPlayer,
        *,
        event_name: str = "state",
        position_override_ms: int | None = None,
    ) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_guild_enabled(guild.id):
            return

        hub = self.registry.get_hub(guild.id)
        current_track = getattr(player, "current", None)
        chapter = getattr(player, "current_chapter", None)
        chapter_title = chapter.name if chapter is not None else None
        raw_loop = getattr(player.queue, "loop_mode", None)
        loop_name = str(getattr(raw_loop, "name", "OFF") or "OFF")

        hub.state.now_playing = _track_to_info(current_track, chapter_title=chapter_title) if current_track else None
        hub.state.queue = [_track_to_info(item) for item in list(player.queue)]
        hub.state.auto_queue = [_track_to_info(item) for item in list(getattr(player, "_auto_queue", ()))]
        hub.state.paused = getattr(player, "_paused", None) is True or bool(getattr(player, "is_paused", False))
        if position_override_ms is not None and current_track is not None:
            hub.state.position_ms = max(0, position_override_ms)
        else:
            hub.state.position_ms = max(0, int(getattr(player, "position", 0) or 0)) if current_track else 0
        hub.state.connected = bool(getattr(player, "is_connected", False))
        hub.state.sponsorblock_skips = int(getattr(player, "segments_skipped", 0) or 0)
        hub.state.loop_mode = loop_name
        hub.state.autoplay = bool(getattr(player, "is_autoplay_enabled", True))
        hub.state.mark_position_synced()
        display_name = LIVE_STATION_DISPLAY_NAME if self.is_station_guild(guild.id) else guild.name
        hub.update_state(event_name=event_name, guild_name=display_name)
        self._schedule_station_topup(player)

    def sync_player_position(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_guild_enabled(guild.id):
            return

        hub = self.registry.find_hub(guild.id)
        if hub is None:
            return

        current_track = getattr(player, "current", None)
        if current_track is None:
            hub.state.position_ms = 0
            hub.state.position_synced_at = None
            return

        raw_position = getattr(player, "_last_position", None)
        if raw_position is None:
            raw_position = getattr(player, "position", 0)
        hub.state.position_ms = max(0, int(raw_position or 0))
        hub.state.connected = bool(getattr(player, "is_connected", False))
        hub.state.mark_position_synced()

    def clear_guild_state(self, guild_id: int) -> None:
        hub = self.registry.find_hub(guild_id)
        if hub is None:
            return
        hub.reset_audio()
        hub.state.now_playing = None
        hub.state.queue = []
        hub.state.auto_queue = []
        hub.state.paused = False
        hub.state.position_ms = 0
        hub.state.position_synced_at = None
        hub.state.connected = False
        hub.state.sponsorblock_skips = 0
        hub.state.loop_mode = "OFF"
        hub.state.autoplay = True
        hub.update_state(event_name="state")

    @staticmethod
    def _is_unspecified_bind_host(host: str) -> bool:
        try:
            return ipaddress.ip_address(host).is_unspecified
        except ValueError:
            return False

    def _build_origin(self) -> str:
        base = self.config.public_base_url.strip().rstrip("/")
        if not base:
            port = self.http_server.bound_port or self.config.port
            host = "127.0.0.1" if self._is_unspecified_bind_host(self.config.host) else self.config.host
            base = f"http://{host}:{port}"
        return base

    def _build_urls(self, guild_id: int, token: str) -> tuple[str, str]:
        base = self._build_origin()
        return f"{base}/r/{guild_id}?token={token}", f"{base}/r/{guild_id}/stream?token={token}"

    def _build_public_urls(self, guild_id: int) -> tuple[str, str]:
        base = self._build_origin()
        if self.is_station_guild(guild_id):
            return f"{base}/live", f"{base}/live/stream"
        return f"{base}/public/{guild_id}", f"{base}/public/{guild_id}/stream"

    async def _can_manage(self, ctx: commands.Context[Any]) -> bool:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return False
        if ctx.author.guild_permissions.administrator or ctx.author.guild_permissions.manage_guild:
            return True
        return await self.bot.is_owner(ctx.author)

    @staticmethod
    def _build_link_embed(guild_name: str, web_url: str, stream_url: str, *, title: str) -> discord.Embed:
        embed = discord.Embed(
            title=title,
            description=(
                f"Read-only WebRadio access for **{guild_name}**.\n\n"
                f"**Web Player:** {web_url}\n"
                f"**Direct Ogg/Opus Stream (VLC / mpv):** `{stream_url}`\n\n"
                "Keep this link private to friends you want listening; admins can `/radio rotate` to revoke it."
            ),
            color=discord.Color.teal(),
        )
        return embed

    @commands.hybrid_command(name="enable", description="Enable WebRadio streaming for this server")
    async def enable_radio(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can enable WebRadio.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_enabled(ctx.guild.id, True)
        self._cache_settings(settings)

        voice_client = ctx.guild.voice_client
        if isinstance(voice_client, CustomPlayer):
            try:
                await voice_client.set_webradio_enabled(True)
            except (pomice.NodeException, pomice.PomiceException, OSError) as exc:
                logger.warning("Failed to attach LavaRadio filter on guild %s: %s", ctx.guild.id, exc)
            self.sync_player_state(voice_client, event_name="state")

        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(ctx.guild.name, web_url, stream_url, title="WebRadio Enabled")
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="disable", description="Disable WebRadio streaming for this server")
    async def disable_radio(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can disable WebRadio.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_enabled(ctx.guild.id, False)
        self._cache_settings(settings)

        voice_client = ctx.guild.voice_client
        if isinstance(voice_client, CustomPlayer):
            try:
                await voice_client.set_webradio_enabled(False)
            except (pomice.NodeException, pomice.PomiceException, OSError) as exc:
                logger.warning("Failed to remove LavaRadio filter on guild %s: %s", ctx.guild.id, exc)
        self.clear_guild_state(ctx.guild.id)
        self.registry.disconnect_guild(ctx.guild.id)

        embed = discord.Embed(
            title="WebRadio Disabled",
            description="WebRadio streaming has been stopped for this server.",
            color=discord.Color.orange(),
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="link", description="Get the private WebRadio URL for this server")
    async def radio_link(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return

        async with db.get_session_context(commit=False) as session:
            settings = await WebRadioRepository(session).get_by_guild_id(ctx.guild.id)
        if settings is None or not settings.enabled:
            await ctx.send(
                "WebRadio is disabled for this server. Ask a manager to run `/radio enable`.",
                ephemeral=True,
            )
            return

        self._cache_settings(settings)
        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(ctx.guild.name, web_url, stream_url, title="WebRadio Listen Link")
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="rotate", description="Rotate the WebRadio access token and revoke old links")
    async def rotate_radio_token(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can rotate the WebRadio token.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).rotate_token(ctx.guild.id)
        self._cache_settings(settings)
        self.registry.disconnect_guild(ctx.guild.id)

        if not settings.enabled:
            await ctx.send(
                "Rotated WebRadio token while WebRadio remains disabled. Run `/radio enable` to broadcast.",
                ephemeral=True,
            )
            return

        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(
            ctx.guild.name,
            web_url,
            stream_url,
            title="WebRadio Token Rotated",
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="public", description="Toggle tokenless public WebRadio sharing for this server")
    @app_commands.describe(enabled="Allow tokenless /public playback (omit to toggle)")
    async def toggle_public_radio(self, ctx: commands.Context[Any], enabled: bool | None = None) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can change WebRadio visibility.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            repo = WebRadioRepository(session)
            current = await repo.get_or_create_settings(ctx.guild.id)
            target = (not current.is_public) if enabled is None else enabled
            if target and not current.enabled:
                await ctx.send("Enable WebRadio first with `/radio enable` before making it public.", ephemeral=True)
                return
            settings = await repo.set_public(ctx.guild.id, target)

        self._cache_settings(settings)
        if not settings.is_public:
            self.registry.disconnect_guild(ctx.guild.id)

        if settings.is_public:
            web_url, stream_url = self._build_public_urls(ctx.guild.id)
            embed = discord.Embed(
                title="WebRadio Public Link Enabled",
                description=(
                    f"Anyone with the link can now listen to **{ctx.guild.name}** without a token.\n\n"
                    f"**Public Web Player:** {web_url}\n"
                    f"**Public Ogg/Opus Stream:** `{stream_url}`"
                ),
                color=discord.Color.teal(),
            )
        else:
            embed = discord.Embed(
                title="WebRadio Set To Private",
                description="Tokenless public links have been disabled and directory listing was cleared.",
                color=discord.Color.orange(),
            )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(
        name="discoverable", description="List or hide this server on the public station directory"
    )
    @app_commands.describe(enabled="Show on / and /stations directory (omit to toggle)")
    async def toggle_discoverable_radio(self, ctx: commands.Context[Any], enabled: bool | None = None) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can change directory listing.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            repo = WebRadioRepository(session)
            current = await repo.get_or_create_settings(ctx.guild.id)
            target = (not current.is_discoverable) if enabled is None else enabled
            if target and (not current.enabled or not current.is_public):
                await ctx.send(
                    "Directory listing requires WebRadio to be enabled and public (`/radio public enabled:true`).",
                    ephemeral=True,
                )
                return
            settings = await repo.set_discoverable(ctx.guild.id, target)

        self._cache_settings(settings)

        status_text = (
            "listed in the public station directory"
            if settings.is_discoverable
            else "hidden from the public station directory"
        )
        embed = discord.Embed(
            title="WebRadio Directory Updated",
            description=f"**{ctx.guild.name}** is now {status_text}.",
            color=discord.Color.teal() if settings.is_discoverable else discord.Color.orange(),
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="station_status", description="Configure 24/7 radio Discord status messages")
    @app_commands.describe(mode="silent disables channel updates; single_message edits one status embed")
    async def set_station_status_command(
        self,
        ctx: commands.Context[Any],
        mode: Literal["silent", "single_message"] | None = None,
    ) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can update station status mode.", ephemeral=True)
            return
        if not self.is_station_guild(ctx.guild.id):
            await ctx.send("This server is not configured as the 24/7 radio station.", ephemeral=True)
            return

        if mode is None:
            current_mode = self.get_station_status_mode(ctx.guild.id)
            await ctx.send(f"Current station status mode: **{current_mode}**.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_station_status_mode(ctx.guild.id, mode)
        self._cache_settings(settings)
        player = self._get_guild_player(ctx.guild.id)
        if player is not None and mode == "single_message":
            await self.update_station_status_message(player)

        await ctx.send(f"Station Discord status mode set to **{mode}**.", ephemeral=True)

    def _is_oauth_configured(self) -> bool:
        oauth = self.config.oauth
        client_id = oauth.client_id.strip() or (str(self.bot.user.id) if self.bot.user is not None else "")
        return bool(client_id and oauth.client_secret.strip())

    @commands.hybrid_command(name="controllers", description="Configure who can control playback from the WebRadio UI")
    @app_commands.describe(
        mode="off (read-only), dj (managers + DJ role), or members (all server members)",
        dj_role="Role allowed to control playback when mode is dj",
        clear_dj_role="Clear the configured DJ role",
    )
    async def set_controllers_command(
        self,
        ctx: commands.Context[Any],
        mode: Literal["off", "dj", "members"] | None = None,
        dj_role: discord.Role | None = None,
        clear_dj_role: bool = False,
    ) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send(
                "Only server managers or the bot owner can configure web controller permissions.", ephemeral=True
            )
            return

        if mode is None and dj_role is None and not clear_dj_role:
            async with db.get_session_context(commit=False) as session:
                current = await WebRadioRepository(session).get_by_guild_id(ctx.guild.id)
            current_mode = current.control_mode if current is not None else "off"
            current_role_id = current.dj_role_id if current is not None else None
            role_text = f"<@&{current_role_id}>" if current_role_id is not None else "None"
            oauth_note = (
                "Discord OAuth2 login is configured."
                if self._is_oauth_configured()
                else "Discord OAuth2 client credentials are not configured yet (`[webradio.oauth]`)."
            )
            embed = discord.Embed(
                title="WebRadio Controller Permissions",
                description=(f"**Control Mode:** `{current_mode}`\n**DJ Role:** {role_text}\n**OAuth2:** {oauth_note}"),
                color=discord.Color.teal(),
            )
            await ctx.send(embed=embed, ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_control_settings(
                ctx.guild.id,
                control_mode=mode,
                dj_role_id=dj_role.id if dj_role is not None else None,
                clear_dj_role=clear_dj_role,
            )
        self._cache_settings(settings)
        hub = self.registry.find_hub(ctx.guild.id)
        if hub is not None:
            hub.update_state(event_name="state")

        role_text = f"<@&{settings.dj_role_id}>" if settings.dj_role_id is not None else "None"
        warning = ""
        if settings.control_mode == "dj" and settings.dj_role_id is None:
            warning = "\nNote: No DJ role is selected yet, so only server managers/admins can control playback."
        if not self._is_oauth_configured():
            warning += "\nNote: `[webradio.oauth].client_secret` is not set, so browser OAuth2 sign-in is disabled."

        embed = discord.Embed(
            title="WebRadio Controller Updated",
            description=f"**Control Mode:** `{settings.control_mode}`\n**DJ Role:** {role_text}{warning}",
            color=discord.Color.teal() if settings.control_mode != "off" else discord.Color.orange(),
        )
        await ctx.send(embed=embed, ephemeral=True)


async def setup(bot: Nameless) -> None:
    await bot.add_cog(WebRadioCog(bot))
    logger.info("WebRadio cog loaded successfully!")


async def teardown(bot: Nameless) -> None:
    cog = bot.get_cog("webradio")
    await bot.remove_cog("webradio")
    if isinstance(cog, WebRadioCog):
        await cog.shutdown()
    logger.info("WebRadio cog unloaded!")
