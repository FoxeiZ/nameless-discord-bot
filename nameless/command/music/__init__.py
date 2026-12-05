from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import math
import random
from typing import TYPE_CHECKING, Literal, cast, final, override

import aiohttp
import discord
import pomice
from discord import app_commands
from discord.ext import commands
from discord.utils import escape_markdown

from nameless.command.music.node import ResumableNode
from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    normalize_sponsorblock_categories,
    resolve_sponsorblock_categories,
)
from nameless.command.music.telemetry import collect_node_telemetry
from nameless.config import LavalinkNode
from nameless.custom.ui import NamelessPaginatedView
from nameless.db import MusicStatsRepository, PlayerSettingsRepository, db

from .cache import TrackCache
from .exceptions import (
    AutoplayDisabledError,
    EmptyQueueError,
    InvalidParameterError,
    InvalidPositionError,
    InvalidVolumeError,
    MusicError,
    NoTracksFoundError,
    TrackLoadFailedError,
    TrackNotSeekableError,
)
from .player import CustomPlayer, SponsorBlockSegment, TrackChapter
from .player_manager import PlayerManager
from .service import LavalinkService
from .ui.embeds import (
    create_added_embed,
    create_eq_preview_embed,
    create_error_embed,
    create_error_embed_from_exception,
    create_guild_defaults_embed,
    create_info_embed,
    create_listening_stats_embed,
    create_music_overview_embed,
    create_node_stats_embed,
    create_now_playing_embed,
    create_playlist_embed,
    create_queue_embed,
    create_sponsorblock_embed,
    create_success_embed,
    format_duration,
)
from .ui.options import EQSettingsView, SponsorBlockSettingsView
from .ui.track_selector import TrackSelector
from .ui.views import NodeTelemetryView
from .ui.vote_skip import VoteSkipView

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any

    from nameless.nameless import Nameless


__all__ = ["MusicCommands"]

SOURCE_MAPPING = {
    "youtube": pomice.SearchType.ytsearch,
    "soundcloud": pomice.SearchType.scsearch,
    "ytmusic": pomice.SearchType.ytmsearch,
}


def _describe_resolved_source(
    results: list[pomice.Track] | pomice.Playlist | None,
    requested_source: str,
) -> str:
    """Return a concise source label for logging resolved track or playlist results."""
    first_track: pomice.Track | None = None
    if isinstance(results, pomice.Playlist):
        if results.tracks:
            first_track = results.tracks[0]
        else:
            return results.playlist_type.value
    elif results:
        first_track = results[0]

    if first_track is None:
        return requested_source

    track_info = cast("dict[str, object]", first_track.info)
    source_name = track_info.get("sourceName")
    if isinstance(source_name, str) and source_name:
        return source_name
    return first_track.track_type.value


def _unwrap_command_error(error: Exception) -> Exception:
    """Unwrap nested command error wrappers such as HybridCommandError and CommandInvokeError."""
    current: Exception = error
    seen: set[int] = {id(current)}
    while True:
        nested = getattr(current, "original", None)
        if not isinstance(nested, Exception) or id(nested) in seen:
            return current
        seen.add(id(nested))
        current = nested


@final
class MusicCommands(commands.GroupCog, name="music"):
    __slots__ = (
        "_connect_task",
        "_lavalink_nodes",
        "bot",
        "cache",
        "lavalink_service",
        "node_pool",
        "player_manager",
        "track_selector",
    )

    if TYPE_CHECKING:
        bot: Nameless
        lavalink_service: LavalinkService | None
        node_pool: pomice.NodePool
        _connect_task: asyncio.Task[None] | None
        _lavalink_nodes: list[LavalinkNode]

    def __init__(
        self,
        bot: Nameless,
        lavalink_service: LavalinkService | None = None,
        nodes: Sequence[LavalinkNode] | None = None,
    ):
        self.bot = bot
        self.lavalink_service = lavalink_service

        self.player_manager = PlayerManager(bot)
        self.track_selector = TrackSelector()
        self.cache = TrackCache()

        self.node_pool = pomice.NodePool()
        self._lavalink_nodes = list(nodes) if nodes is not None else list(bot.config.music.nodes)
        self._connect_task = self.bot.loop.create_task(self.connect_nodes())

    async def connect_nodes(self, max_retries: int = 5, retry_delay: int = 5) -> None:
        logging.info("Waiting for Discord connection before connecting to Lavalink...")
        await self.bot.wait_until_ready()
        logging.info("Discord ready. Connecting to Lavalink nodes...")

        pending_nodes = self._lavalink_nodes.copy()
        music_config = self.bot.config.music
        spotify_client_id = music_config.spotify_client_id or None
        spotify_client_secret = music_config.spotify_client_secret or None
        if bool(spotify_client_id) != bool(spotify_client_secret):
            logging.warning(
                "Spotify client credentials are only partially configured; Spotify URL resolution remains disabled"
            )

        for retry_attempt in range(max_retries + 1):
            if not pending_nodes:
                break

            if retry_attempt > 0:
                retry_timer = retry_delay * retry_attempt
                logging.info("Retry attempt %d/%d after %d seconds...", retry_attempt, max_retries, retry_timer)
                await asyncio.sleep(retry_timer)

            nodes_to_retry = pending_nodes.copy()
            pending_nodes.clear()

            for try_node in nodes_to_retry:
                resume_key = f"nameless-{try_node.identifier}" if music_config.resume_timeout > 0 else None
                node = ResumableNode(
                    pool=pomice.NodePool,
                    bot=self.bot,
                    host=try_node.host,
                    port=try_node.port,
                    password=try_node.password,
                    identifier=try_node.identifier,
                    secure=try_node.secure,
                    resume_key=resume_key,
                    resume_timeout=music_config.resume_timeout,
                    spotify_client_id=spotify_client_id,
                    spotify_client_secret=spotify_client_secret,
                    apple_music=music_config.apple_music,
                    fallback=True,
                )
                try:
                    await node.connect()
                    self.node_pool.nodes[node._identifier] = node
                    logging.info("Connected to Lavalink node: %s", node._identifier)
                except Exception as e:
                    # manual cleanup
                    with contextlib.suppress(Exception):
                        await node._session.close()
                    with contextlib.suppress(Exception):
                        await node._websocket.close()

                    node_id = try_node.identifier
                    pending_nodes.append(try_node)
                    if retry_attempt < max_retries:
                        logging.warning(
                            "Failed to connect to node %s (attempt %d/%d): %s",
                            node_id,
                            retry_attempt + 1,
                            max_retries + 1,
                            e,
                        )
                    else:
                        logging.error(
                            "Failed to connect to node %s after %d attempts: %s",
                            node_id,
                            max_retries + 1,
                            e,
                            exc_info=True,
                        )

        if pending_nodes:
            logging.warning("Failed to connect to %d node(s) after %d retry attempts", len(pending_nodes), max_retries)
        else:
            logging.info("Successfully connected to all Lavalink nodes")

        if self._connect_task:
            self._connect_task = None

    async def _record_track_play_event(self, player: CustomPlayer, track: pomice.Track) -> None:
        guild = getattr(player, "guild", None)
        if guild is None:
            return

        requester = getattr(track, "requester", None)
        requester_id: int | None = None
        if requester is not None and not getattr(requester, "bot", False):
            raw_uid = getattr(requester, "id", None)
            if isinstance(raw_uid, int):
                requester_id = raw_uid

        raw_info = getattr(track, "info", None)
        source_name: str | None = None
        if isinstance(raw_info, dict):
            raw_source = cast("dict[str, object]", raw_info).get("sourceName")
            if isinstance(raw_source, str) and raw_source:
                source_name = raw_source
        if not source_name:
            track_type = getattr(track, "track_type", None)
            source_name = str(getattr(track_type, "value", "unknown"))

        try:
            async with db.get_session_context() as session:
                repo = MusicStatsRepository(session)
                event = await repo.record_play_event(
                    guild_id=guild.id,
                    user_id=requester_id,
                    track_title=track.title or "Unknown",
                    track_author=track.author or "Unknown",
                    track_identifier=track.identifier or "",
                    source_name=source_name,
                    duration_ms=max(0, int(track.length or 0)),
                )
            player.set_current_play_event_id(event.Id)
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                logging.debug("Database not initialized; skipping play event recording for guild %s", guild.id)
                return
            logging.warning("Failed to record play event for guild %s: %s", guild.id, exc)
        except Exception as exc:
            logging.warning("Failed to record play event for guild %s: %s", guild.id, exc)

    async def _record_sponsorblock_saved(self, player: CustomPlayer, duration_ms: int) -> None:
        event_id = player.current_play_event_id
        if event_id is None or duration_ms <= 0:
            return

        try:
            async with db.get_session_context() as session:
                repo = MusicStatsRepository(session)
                await repo.add_sponsorblock_saved(event_id, duration_ms)
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                return
            logging.warning("Failed to update SponsorBlock saved time for event %s: %s", event_id, exc)
        except Exception as exc:
            logging.warning("Failed to update SponsorBlock saved time for event %s: %s", event_id, exc)

    @commands.Cog.listener()
    async def on_pomice_track_start(self, player: CustomPlayer, track: pomice.Track):
        player.cancel_disconnect_timer()
        # chapters and SponsorBlock skip stats are reset in CustomPlayer.play() and on_pomice_track_end()
        # because sponsorblock-plugin emits ChaptersLoaded / early SegmentSkipped before TrackStartEvent
        await self._record_track_play_event(player, track)

        if not player.np_message_allowed or player.queue.loop_mode == pomice.LoopMode.TRACK:
            return

        if self.bot.user:
            requester = track.requester or self.bot.user
            embed = create_now_playing_embed(player, track, requester)
            sent_message = await player.send_to_trigger_channel(embed=embed, make_controller=True)
            if sent_message is not None and player.current is track and player.current_chapter is not None:
                # chapters may arrive while disable_last_control_view or send is awaiting Discord
                expected_chapter_line = f"📑 **{escape_markdown(player.current_chapter.name)}**"
                if expected_chapter_line not in (embed.description or ""):
                    await player.update_now_playing_embed(message=sent_message, user=requester)

    @commands.Cog.listener()
    async def on_pomice_track_end(self, player: CustomPlayer, track: pomice.Track, reason: str):
        logging.info(
            "Track ended in guild %s, reason: %s, track_title: %s",
            player.guild.id if player.guild else "Unknown",
            reason,
            track.title,
        )
        reason = reason.lower()
        if reason != "replaced":
            player.reset_sponsorblock_stats()
            player.reset_chapters()
        # https://lavalink.dev/api/websocket.html#track-end-reason
        # https://github.com/lavalink-devs/Lavalink/blob/71cde9161ffd4fdbeba99e0f2d8d766904056926/protocol/src/commonMain/kotlin/dev/arbjerg/lavalink/protocol/v4/messages.kt#L164-L200
        if reason in ("finished", "loadfailed", "stopped"):
            await player.do_next()

    @commands.Cog.listener()
    async def on_pomice_track_stuck(self, player: CustomPlayer, track: pomice.Track, _threshold: int):
        logging.warning("Track stuck: %s in guild %s", track.title, player.guild.id if player.guild else "Unknown")
        # await player.do_next()

    @commands.Cog.listener()
    async def on_pomice_track_exception(self, player: CustomPlayer, track: pomice.Track, exception: dict[str, str]):
        logging.error(
            "Track exception: %s in guild %s - %s",
            track.title,
            player.guild.id if player.guild else "Unknown",
            "\n\t".join(f"{k}={v}" for k, v in exception.items()),
        )

        cause = exception.get("cause", "Unknown error")
        if "403" in cause or "java.lang.RuntimeException" in cause:
            embed = create_error_embed("Playback Error", f"Cannot play track: {cause}")
            await player.send_to_trigger_channel(embed=embed, make_controller=False)
            await player.disable_last_control_view()
        else:
            embed = create_error_embed("Playback Error", f"An error occurred: {cause}")
            await player.send_to_trigger_channel(embed=embed, make_controller=False)

    @commands.Cog.listener()
    async def on_pomice_segment_skipped(self, player: CustomPlayer, segment: SponsorBlockSegment) -> None:
        guild_id = player.guild.id if player.guild else "Unknown"
        track_title = player.current.title if player.current else "Unknown track"
        start_fmt = format_duration(segment.start)
        end_fmt = format_duration(segment.end)
        logging.info(
            "SponsorBlock skipped '%s' segment (%s -> %s) on '%s' in guild %s",
            segment.category,
            start_fmt,
            end_fmt,
            track_title,
            guild_id,
        )
        player.record_segment_skipped(segment)
        await player.update_now_playing_embed()
        await self._record_sponsorblock_saved(player, segment.duration_ms)

    @commands.Cog.listener()
    async def on_pomice_chapter_started(self, player: CustomPlayer, chapter: TrackChapter) -> None:
        guild_id = player.guild.id if player.guild else "Unknown"
        logging.debug(
            "Chapter '%s' (%s) started in guild %s",
            chapter.name,
            format_duration(chapter.start),
            guild_id,
        )
        await player.update_now_playing_embed()

    async def _destroy_player_safely(self, player: CustomPlayer) -> bool:
        if getattr(player, "_is_destroying", False) is True:
            return False
        player._is_destroying = True
        player.cancel_disconnect_timer()
        with contextlib.suppress(KeyError):
            await player.destroy()
        return True

    @commands.Cog.listener()
    async def on_pomice_websocket_closed(self, payload: pomice.WebSocketClosedPayload) -> None:
        guild = payload.guild
        if guild is None:
            logging.warning(
                "Voice websocket closed for unknown guild (code=%s, by_remote=%s)",
                payload.code,
                payload.by_remote,
            )
            return

        player = await self.player_manager.get_player_by_guild_id(guild.id)

        if payload.code == 1000:
            logging.debug(
                "Voice websocket closed normally in guild %s (code=1000, by_remote=%s)",
                guild.id,
                payload.by_remote,
            )
            return

        if payload.code in (4014, 4022):
            logging.info(
                "Voice websocket disconnected in guild %s (code=%s, by_remote=%s)",
                guild.id,
                payload.code,
                payload.by_remote,
            )
            if player is not None and await self._destroy_player_safely(player):
                embed = create_info_embed("Disconnected", "Voice connection was closed.")
                await player.send_to_trigger_channel(embed=embed, make_controller=False)
            return

        if payload.code in (4006, 4015):
            reason_label = "Voice session expired" if payload.code == 4006 else "Voice server crashed"
            logging.warning(
                "%s in guild %s (code=%s, by_remote=%s); attempting recovery",
                reason_label,
                guild.id,
                payload.code,
                payload.by_remote,
            )
            if player is None:
                return

            voice_channel = player.channel
            has_active_playback = player.current is not None or not player.queue.is_empty
            if not isinstance(voice_channel, (discord.VoiceChannel, discord.StageChannel)) or not has_active_playback:
                if await self._destroy_player_safely(player):
                    embed = create_info_embed("Voice Connection Lost", f"{reason_label}; playback stopped.")
                    await player.send_to_trigger_channel(embed=embed, make_controller=False)
                return

            auto_pause_enabled = player.is_auto_pause_enabled
            try:
                await self.player_manager.create_snapshot(player)
                await self._destroy_player_safely(player)
                reconnected = await voice_channel.connect(self_deaf=True, cls=CustomPlayer)
                reconnected_player = cast("CustomPlayer", guild.voice_client or reconnected)
                reconnected_player.set_auto_pause(auto_pause_enabled)
                await self.player_manager.restore_snapshot(reconnected_player)
                logging.info("Recovered voice session in guild %s after close code %s", guild.id, payload.code)
            except Exception as exc:
                logging.error(
                    "Failed to recover voice session in guild %s after close code %s: %s",
                    guild.id,
                    payload.code,
                    exc,
                    exc_info=True,
                )
                embed = create_error_embed(
                    "Voice Connection Lost",
                    f"{reason_label} and automatic reconnection failed.",
                )
                await player.send_to_trigger_channel(embed=embed, make_controller=False)
            return

        logging.warning(
            "Unhandled voice websocket close in guild %s (code=%s, by_remote=%s)",
            guild.id,
            payload.code,
            payload.by_remote,
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if not member.guild:
            return

        player = await self.player_manager.get_player_by_guild_id(member.guild.id)
        if not player:
            return

        if self.bot.user is None:
            return

        if member.id == self.bot.user.id:
            if not after.channel and await self._destroy_player_safely(player):
                embed = create_info_embed("Disconnected", "I have been disconnected from the voice channel.")
                await player.send_to_trigger_channel(embed=embed, make_controller=False)
            return

        if not isinstance(player.channel, (discord.VoiceChannel, discord.StageChannel)):
            return

        bot_channel = player.channel
        if bot_channel not in (before.channel, after.channel):
            return

        human_members = [m for m in bot_channel.members if not m.bot]
        if not human_members:
            if player.is_auto_pause_enabled and player.is_playing and not player.is_paused:
                await player.set_pause(True)
                player._auto_paused_by_empty_vc = True
                embed = create_info_embed(
                    "Auto-Paused",
                    "Playback has been auto-paused because everyone left the voice channel. "
                    "It will automatically resume when someone joins.",
                )
                await player.send_to_trigger_channel(embed=embed, make_controller=False)
            player.start_disconnect_timer()
        else:
            player.cancel_disconnect_timer()
            if player._auto_paused_by_empty_vc and player.is_paused:
                await player.set_pause(False)
                player._auto_paused_by_empty_vc = False
                embed = create_info_embed(
                    "Resumed",
                    "Playback has resumed because a user joined the voice channel.",
                )
                await player.send_to_trigger_channel(embed=embed, make_controller=False)

    @override
    async def cog_command_error(self, ctx: commands.Context[Any], error: Exception) -> None:
        unwrapped = _unwrap_command_error(error)
        if isinstance(unwrapped, (MusicError, commands.CommandError)):
            embed = create_error_embed_from_exception("Error", unwrapped)
            await ctx.send(embed=embed)
            return

        logging.error(
            "Unhandled error in music command %s: %s",
            ctx.command,
            unwrapped,
            exc_info=unwrapped,
        )
        embed = create_error_embed(
            "Music Command Error",
            "Something went wrong while running this music command. Please try again.",
        )
        await ctx.send(embed=embed)

    async def _search_tracks(
        self, query: str, source: str, player: CustomPlayer
    ) -> list[pomice.Track] | pomice.Playlist | None:
        cached_result = self.cache.get(query, source)
        if cached_result:
            return cached_result

        search_type = SOURCE_MAPPING.get(source, pomice.SearchType.ytsearch)
        try:
            results = await player.get_tracks(query, search_type=search_type)
        except pomice.TrackLoadError as exc:
            logging.warning(
                "Track lookup failed in guild %s for query '%s' (source='%s'): %s",
                player.guild.id if player.guild else "Unknown",
                query,
                source,
                exc,
            )
            raise TrackLoadFailedError(query, str(exc)) from exc

        if results:
            resolved_source = _describe_resolved_source(results, source)
            result_count = len(results.tracks) if isinstance(results, pomice.Playlist) else len(results)
            logging.info(
                "Resolved %d track(s) in guild %s via source '%s' (requested='%s')",
                result_count,
                player.guild.id if player.guild else "Unknown",
                resolved_source,
                source,
            )

        if isinstance(results, list):
            self.cache.set(query, source, results)

        return results

    async def _add_tracks_to_queue(
        self, player: CustomPlayer, tracks: list[pomice.Track], requester: discord.Member, position: int = 0
    ) -> int:
        if not tracks:
            return 0

        for track in tracks:
            track.requester = requester

        total_size = len(player.queue) + len(tracks)
        if player.queue.max_size and (total_size > player.queue.max_size):
            raise commands.CommandError(f"Queue size limit exceeded! Maximum {player.queue.max_size} tracks allowed.")

        if position <= 0:
            player.queue.extend(tracks)
        else:
            queue_list = list(player.queue._queue)
            insert_pos = min(position - 1, len(queue_list))
            queue_list[insert_pos:insert_pos] = tracks
            player.queue.clear()
            player.queue.extend(queue_list)

        return len(tracks)

    @commands.hybrid_command()
    @app_commands.describe(channel="Voice channel to connect to")
    async def connect(
        self,
        ctx: commands.Context[Nameless],
        channel: discord.VoiceChannel | discord.StageChannel | None = None,
        bypass_checks: bool = False,
    ) -> None:
        await ctx.defer()

        player = await self.player_manager.connect_to_voice(ctx, channel, bypass_checks=bypass_checks)
        if player and ctx.guild:
            embed = create_success_embed("Connected", f"Connected to **{player.channel.name}**")
            await player.send_to_channel(ctx, embed=embed, make_controller=True)
        else:
            raise commands.CommandError("Failed to connect to voice channel")

    @commands.hybrid_command(aliases=["dc", "leave"])
    @app_commands.guild_only()
    async def disconnect(self, ctx: commands.Context[Nameless]) -> None:
        success = await self.player_manager.disconnect_player(ctx)
        if success:
            embed = create_success_embed("Disconnected", "Successfully disconnected from voice channel")
        else:
            embed = create_error_embed("Not Connected", "I'm not connected to a voice channel")
        await ctx.send(embed=embed)

    @commands.hybrid_command(aliases=["p", "add"])
    @app_commands.guild_only()
    @app_commands.describe(
        query="Song name, URL, or playlist to play",
        position="Position in queue (0 = end)",
        source="Music source to search",
        shuffle="Shuffle tracks before adding",
    )
    @app_commands.choices(
        source=[
            app_commands.Choice(name=name.title(), value=value)
            for name, value in {"youtube": "youtube", "youtube_music": "ytmusic", "soundcloud": "soundcloud"}.items()
        ]
    )
    async def play(
        self,
        ctx: commands.Context[Nameless],
        query: str,
        position: int = 0,
        source: str = "youtube",
        shuffle: bool = False,
    ) -> None:
        await ctx.defer()

        player = await self.player_manager.get_or_create_player(ctx)

        results = await self._search_tracks(query, source, player)
        if not results:
            raise NoTracksFoundError(query)

        tracks: list[pomice.Track]
        if isinstance(results, pomice.Playlist):
            tracks = results.tracks
            embed = create_playlist_embed(results)
        else:
            tracks = await self.track_selector.select_tracks(ctx, results)
            if not tracks:
                return

            embed = create_added_embed(tracks, len(tracks))

        if shuffle:
            random.shuffle(tracks)

        await self._add_tracks_to_queue(player, tracks, cast("discord.Member", ctx.author), position)

        if player.current:
            await player.update_now_playing_embed()

        if not player.is_playing and player.queue:
            await player.play(player.queue.get())

        await player.send_to_channel(ctx, embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def pause(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if player.is_paused:
            embed = create_info_embed("Already Paused", "The player is already paused")
        else:
            await player.set_pause(True)
            await player.update_now_playing_embed()
            embed = create_success_embed("Paused", "Playback has been paused")

        await player.send_to_channel(ctx, embed=embed, make_controller=True)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def resume(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.is_paused:
            embed = create_info_embed("Already Playing", "The player is already playing")
        else:
            await player.set_pause(False)
            await player.update_now_playing_embed()
            embed = create_success_embed("Resumed", "Playback has been resumed")

        await player.send_to_channel(ctx, embed=embed, make_controller=True)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def skip(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.current:
            raise EmptyQueueError()

        current_track = player.current
        await player.stop()

        embed = create_success_embed("Skipped", f"Skipped **{current_track.title}**")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def voteskip(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.current:
            raise EmptyQueueError()

        if player.vote_skip_in_progress:
            await ctx.send("A vote to skip this track is already in progress.", ephemeral=True)
            return

        vc_members = [m for m in player.channel.members if not m.bot]
        required = (len(vc_members) // 2) + 1

        async with player.vote_skip_context():
            view = VoteSkipView(player, ctx.author.id, required, timeout=60)
            embed = view.create_embed(player.current.title, ctx.author.display_name)

            message = await ctx.send(embed=embed, view=view)
            view.set_message(message)
            await view.wait()

            track_title = player.current.title if player.current else "track"
            final_embed = view.create_result_embed(track_title, ctx.author.display_name)
            await message.edit(embed=final_embed, view=None)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def history(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.history:
            await ctx.send("No history found.")
            return

        history_text: list[str] = []
        for i, track in enumerate(iter(player.history), 1):
            history_text.append(f"{i}. **{track.title}**")

        embed = discord.Embed(
            title="Ã°Å¸â€œÅ“ Recently Played", description="\n".join(history_text), color=discord.Color.blue()
        )
        await ctx.send(embed=embed)

    async def _collect_telemetry_and_gateway(self) -> tuple[list[Any], float | None]:
        nodes = list(self.node_pool.nodes.values())
        snapshots = list(await asyncio.gather(*(collect_node_telemetry(node) for node in nodes))) if nodes else []
        raw_latency = getattr(self.bot, "latency", float("nan"))
        gateway_latency_ms = (
            raw_latency * 1000.0
            if isinstance(raw_latency, (int, float)) and math.isfinite(raw_latency) and raw_latency >= 0
            else None
        )
        return snapshots, gateway_latency_ms

    async def _build_node_stats_embed(self) -> discord.Embed:
        snapshots, gateway_latency_ms = await self._collect_telemetry_and_gateway()
        return create_node_stats_embed(snapshots, gateway_latency_ms=gateway_latency_ms)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(view="Stats view: overview (default), guild, me, or node (full telemetry)")
    async def stats(
        self,
        ctx: commands.Context[Nameless],
        view: Literal["overview", "guild", "me", "node"] = "overview",
    ) -> None:
        await ctx.defer()

        if view == "node":
            embed = await self._build_node_stats_embed()
            telemetry_view = NodeTelemetryView(self._build_node_stats_embed, timeout=60.0)
            message = await ctx.send(embed=embed, view=telemetry_view)
            telemetry_view.message = message
            return

        if ctx.guild is None:
            raise commands.CommandError("This command can only be used in a server!")

        if view == "guild":
            guild_stats = None
            try:
                async with db.get_session_context(commit=False) as session:
                    guild_stats = await MusicStatsRepository(session).get_guild_stats(ctx.guild.id)
            except RuntimeError as exc:
                if "not initialized" not in str(exc).lower():
                    raise
            embed = create_listening_stats_embed(guild_stats, scope_label=ctx.guild.name, is_personal=False)
            await ctx.send(embed=embed)
            return

        if view == "me":
            user_stats = None
            try:
                async with db.get_session_context(commit=False) as session:
                    user_stats = await MusicStatsRepository(session).get_user_stats(ctx.guild.id, ctx.author.id)
            except RuntimeError as exc:
                if "not initialized" not in str(exc).lower():
                    raise
            embed = create_listening_stats_embed(user_stats, scope_label=ctx.author.display_name, is_personal=True)
            await ctx.send(embed=embed)
            return

        snapshots, gateway_latency_ms = await self._collect_telemetry_and_gateway()
        guild_stats = None
        try:
            async with db.get_session_context(commit=False) as session:
                guild_stats = await MusicStatsRepository(session).get_guild_stats(ctx.guild.id, top_limit=1)
        except RuntimeError as exc:
            if "not initialized" not in str(exc).lower():
                raise

        active_player = await self.player_manager.get_player_by_guild_id(ctx.guild.id)
        embed = create_music_overview_embed(
            guild_name=ctx.guild.name,
            snapshots=snapshots,
            gateway_latency_ms=gateway_latency_ms,
            guild_stats=guild_stats,
            active_player=active_player,
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(index="Queue index (0 for current)")
    async def info(self, ctx: commands.Context[Nameless], index: int = 0) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        track: pomice.Track | None = None
        if index == 0:
            track = player.current
        elif 1 <= index <= len(player.queue):
            track = player.queue[index - 1]

        if not track:
            await ctx.send("Track not found.")
            return

        embed = discord.Embed(title="Track Info", color=discord.Color.blue())
        embed.add_field(name="Title", value=track.title, inline=False)
        embed.add_field(name="Author", value=track.author, inline=True)
        embed.add_field(name="Duration", value=format_duration(track.length), inline=True)
        embed.add_field(name="Identifier", value=f"`{track.identifier}`", inline=True)
        embed.add_field(name="Seekable", value="Yes" if track.is_seekable else "No", inline=True)
        embed.add_field(name="Stream", value="Yes" if track.is_stream else "No", inline=True)
        embed.set_thumbnail(url=track.thumbnail)

        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def stop(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        await player.stop()
        player.queue.clear()

        embed = create_success_embed("Stopped", "Playback stopped and queue cleared")
        await ctx.send(embed=embed)

    @commands.hybrid_group(name="filter", with_app_command=True)
    async def filter(self, ctx: commands.Context[Nameless]):
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @filter.command(name="speed")
    @app_commands.guild_only()
    @app_commands.describe(speed="Playback speed (0.5 - 2.0)")
    async def speed(self, ctx: commands.Context[Nameless], speed: float) -> None:
        if not 0.5 <= speed <= 2.0:
            await ctx.send("Speed must be between 0.5 and 2.0.")
            return

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_speed(speed)

        embed = create_success_embed("Speed Changed", f"Playback speed set to **{speed}x**")
        await ctx.send(embed=embed)

    @filter.command()
    @app_commands.guild_only()
    async def equalizer(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_player(ctx, raise_on_unconnected=True)

        embed = create_eq_preview_embed(player)
        view = EQSettingsView(player)
        msg = await ctx.send(embed=embed, view=view)
        view.message = msg

    @filter.command(name="reset")
    @app_commands.guild_only()
    async def reset(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        await player.reset_all_filters()
        embed = create_success_embed("Filters Reset", "All active audio filters have been cleared")
        await ctx.send(embed=embed)

    @filter.command(name="preset")
    @app_commands.guild_only()
    @app_commands.describe(preset="The audio filter preset to apply")
    async def preset(
        self,
        ctx: commands.Context[Nameless],
        preset: Literal["bassboost", "nightcore", "vaporwave", "lofi", "8d", "metal", "piano", "flat"],
    ) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        applied = await player.apply_preset(preset)
        embed = create_success_embed(
            "Preset Applied",
            f"Filter preset **{applied.name}** applied: {applied.description}",
        )
        await ctx.send(embed=embed)

    @filter.command(name="rotation")
    @app_commands.guild_only()
    @app_commands.describe(hertz="Rotation frequency in Hz (default 0.2 for 8D audio, 0 to disable)")
    async def rotation(self, ctx: commands.Context[Nameless], hertz: float = 0.2) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_rotation(hertz)
        status = f"Rotation set to **{hertz} Hz**" if hertz > 0 else "Rotation filter disabled"
        embed = create_success_embed("Rotation Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="karaoke")
    @app_commands.guild_only()
    @app_commands.describe(
        level="Vocal suppression level (default 1.0, 0 to disable)",
        mono_level="Mono level (default 1.0)",
    )
    async def karaoke(self, ctx: commands.Context[Nameless], level: float = 1.0, mono_level: float = 1.0) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_karaoke(level=level, mono_level=mono_level)
        status = f"Karaoke level set to **{level}**" if level > 0 else "Karaoke filter disabled"
        embed = create_success_embed("Karaoke Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="lowpass")
    @app_commands.guild_only()
    @app_commands.describe(smoothing="Lowpass smoothing factor (default 20.0, 0 to disable)")
    async def lowpass(self, ctx: commands.Context[Nameless], smoothing: float = 20.0) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_lowpass(smoothing=smoothing)
        status = f"Lowpass smoothing set to **{smoothing}**" if smoothing > 0 else "Lowpass filter disabled"
        embed = create_success_embed("Lowpass Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="tremolo")
    @app_commands.guild_only()
    @app_commands.describe(
        frequency="Tremolo frequency (> 0, default 2.0)",
        depth="Tremolo depth (0.0 - 1.0, 0 to disable)",
    )
    async def tremolo(self, ctx: commands.Context[Nameless], frequency: float = 2.0, depth: float = 0.5) -> None:
        if frequency <= 0 or depth > 1.0:
            await ctx.send(
                embed=create_error_embed("Invalid Filter", "Frequency must be > 0 and depth must be <= 1.0.")
            )
            return

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_tremolo(frequency=frequency, depth=depth)
        status = (
            f"Tremolo set to frequency **{frequency}**, depth **{depth}**" if depth > 0 else "Tremolo filter disabled"
        )
        embed = create_success_embed("Tremolo Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="vibrato")
    @app_commands.guild_only()
    @app_commands.describe(
        frequency="Vibrato frequency (> 0 and <= 14.0, default 2.0)",
        depth="Vibrato depth (0.0 - 1.0, 0 to disable)",
    )
    async def vibrato(self, ctx: commands.Context[Nameless], frequency: float = 2.0, depth: float = 0.5) -> None:
        if not 0 < frequency <= 14.0 or depth > 1.0:
            await ctx.send(
                embed=create_error_embed("Invalid Filter", "Frequency must be in (0, 14.0] and depth must be <= 1.0.")
            )
            return

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_vibrato(frequency=frequency, depth=depth)
        status = (
            f"Vibrato set to frequency **{frequency}**, depth **{depth}**" if depth > 0 else "Vibrato filter disabled"
        )
        embed = create_success_embed("Vibrato Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="distortion")
    @app_commands.guild_only()
    @app_commands.describe(scale="Distortion scale (default 1.0, 0 to disable)")
    async def distortion(self, ctx: commands.Context[Nameless], scale: float = 1.0) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_distortion(scale=scale)
        status = f"Distortion scale set to **{scale}**" if scale > 0 else "Distortion filter disabled"
        embed = create_success_embed("Distortion Filter", status)
        await ctx.send(embed=embed)

    @filter.command(name="channelmix")
    @app_commands.guild_only()
    @app_commands.describe(
        left_to_left="Left to left volume (0.0 - 1.0, default 1.0)",
        right_to_right="Right to right volume (0.0 - 1.0, default 1.0)",
        left_to_right="Left to right cross (0.0 - 1.0, default 0.0)",
        right_to_left="Right to left cross (0.0 - 1.0, default 0.0)",
    )
    async def channelmix(
        self,
        ctx: commands.Context[Nameless],
        left_to_left: float = 1.0,
        right_to_right: float = 1.0,
        left_to_right: float = 0.0,
        right_to_left: float = 0.0,
    ) -> None:
        if any(not 0.0 <= val <= 1.0 for val in (left_to_left, right_to_right, left_to_right, right_to_left)):
            await ctx.send(
                embed=create_error_embed("Invalid Filter", "All ChannelMix values must be between 0.0 and 1.0.")
            )
            return

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_channel_mix(
            left_to_left=left_to_left,
            right_to_right=right_to_right,
            left_to_right=left_to_right,
            right_to_left=right_to_left,
        )
        embed = create_success_embed(
            "ChannelMix Filter",
            f"Channel mix set to L->L: **{left_to_left}**, R->R: **{right_to_right}**, "
            f"L->R: **{left_to_right}**, R->L: **{right_to_left}**",
        )
        await ctx.send(embed=embed)

    @commands.hybrid_command(aliases=["q"])
    @app_commands.guild_only()
    @app_commands.describe(export="Export the queue as a downloadable text file")
    async def queue(self, ctx: commands.Context[Nameless], export: bool = False) -> None:
        await ctx.defer()
        player = await self.player_manager.get_or_create_player(ctx)

        if export:
            if not player.queue:
                raise EmptyQueueError()

            content = "\n".join(f"{track.title} - {track.uri}" for track in player.queue)
            file = discord.File(io.BytesIO(content.encode()), filename="queue.txt")
            await ctx.send("Here is your exported queue:", file=file)
            return

        if not player.queue and not player.auto_queue:
            raise EmptyQueueError()

        all_tracks = player.queue._queue

        tracks_per_page = 10
        pages: list[discord.Embed] = []
        total_duration = player.total_duration

        for i in range(0, len(all_tracks), tracks_per_page):
            page_tracks = all_tracks[i : i + tracks_per_page]
            page_num = i // tracks_per_page + 1
            total_pages = (len(all_tracks) + tracks_per_page - 1) // tracks_per_page

            embed = create_queue_embed(page_tracks, page_num, total_pages, total_duration)
            pages.append(embed)

        view = NamelessPaginatedView(ctx, timeout=120)
        view.add_pages(pages)
        view.add_predefined_buttons()
        await view.start()

    @commands.hybrid_command(aliases=["np", "nowplaying", "playing"])
    @app_commands.guild_only()
    async def current(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.current:
            embed = create_info_embed("Nothing Playing", "No track is currently playing")
            await ctx.send(embed=embed)
            return

        embed = create_now_playing_embed(player, player.current, ctx.author)
        await player.send_to_channel(ctx, embed=embed, make_controller=True)

    @commands.hybrid_command(aliases=["random"])
    @app_commands.guild_only()
    async def shuffle(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        player.queue.shuffle()
        embed = create_success_embed("Shuffled", f"Shuffled {len(player.queue)} tracks")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Off", value="OFF"),
            app_commands.Choice(name="Track", value="TRACK"),
            app_commands.Choice(name="Queue", value="QUEUE"),
        ]
    )
    async def loop(self, ctx: commands.Context[Nameless], mode: str | None = None) -> None:
        player = await self.player_manager.get_or_create_player(ctx)
        if not mode:
            await ctx.send(
                embed=create_info_embed(
                    "Loop Mode",
                    "Current loop mode is **{mode}**".format(
                        mode=player.queue.loop_mode.name if player.queue.loop_mode else "OFF"
                    ),
                )
            )
            return

        mode = mode.upper()
        if mode == "OFF":
            player.queue.disable_loop()
        else:
            player.queue.set_loop_mode(pomice.LoopMode[mode])

        # Update the last control message if it exists
        await player.update_now_playing_embed()

        embed = create_success_embed("Loop Mode Changed", f"Loop mode set to **{mode or 'Off'}**")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(volume="Volume level (0-200)")
    async def volume(self, ctx: commands.Context[Nameless], volume: int) -> None:
        if not 0 <= volume <= 200:
            raise InvalidVolumeError(volume)

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_volume(volume)

        # Update the last control message if it exists
        await player.update_now_playing_embed()

        embed = create_success_embed("Volume Changed", f"Volume set to **{volume}%**")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(index="Track number to remove (1-based)")
    async def remove(self, ctx: commands.Context[Nameless], index: int) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        if not 1 <= index <= len(player.queue):
            raise InvalidPositionError(index, len(player.queue))

        removed_track = player.queue[index - 1]
        player.queue.remove(removed_track)

        embed = create_success_embed("Track Removed", f"Removed **{removed_track.title}** from queue")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(from_pos="Current position", to_pos="New position")
    async def move(self, ctx: commands.Context[Nameless], from_pos: int, to_pos: int) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        if not (1 <= from_pos <= len(player.queue)) or not (1 <= to_pos <= len(player.queue)):
            raise commands.CommandError("Invalid positions provided.")

        queue_list = list(player.queue._queue)
        track = queue_list.pop(from_pos - 1)
        queue_list.insert(to_pos - 1, track)

        player.queue.clear()
        player.queue.extend(queue_list)

        embed = create_success_embed("Track Moved", f"Moved **{track.title}** from #{from_pos} to #{to_pos}")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(pos1="First position", pos2="Second position")
    async def swap(self, ctx: commands.Context[Nameless], pos1: int, pos2: int) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        if not (1 <= pos1 <= len(player.queue)) or not (1 <= pos2 <= len(player.queue)):
            raise commands.CommandError("Invalid positions provided.")

        player.queue.swap(pos1 - 1, pos2 - 1)

        embed = create_success_embed("Tracks Swapped", f"Swapped tracks at #{pos1} and #{pos2}")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(index="Position to jump to")
    async def jump(self, ctx: commands.Context[Nameless], index: int) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        if not 1 <= index <= len(player.queue):
            raise InvalidPositionError(index, len(player.queue))

        # Remove tracks before the index
        for _ in range(index - 1):
            player.queue.get()

        await player.stop()
        embed = create_success_embed("Jumped", f"Jumped to track #{index}")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def clear(self, ctx: commands.Context[Nameless]) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.queue:
            raise EmptyQueueError()

        track_count = len(player.queue)
        player.queue.clear()

        embed = create_success_embed("Queue Cleared", f"Removed {track_count} tracks from queue")
        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @app_commands.guild_only()
    async def seek(
        self, ctx: commands.Context[Nameless], hours: int = 0, minutes: int = 0, seconds: int = 0, percent: float = 0.0
    ) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if not player.current:
            embed = create_error_embed("No Track", "No track is currently playing")
            await ctx.send(embed=embed)
            return

        if not player.current.is_seekable:
            raise TrackNotSeekableError()

        if percent > 0:
            position = int(player.current.length * (percent / 100))
        else:
            total_seconds = hours * 3600 + minutes * 60 + seconds
            position = total_seconds * 1000

        if position < 0 or position > player.current.length:
            embed = create_error_embed("Invalid Position", "Seek position is out of track bounds")
            await ctx.send(embed=embed)
            return

        await player.seek(position)

        pos_seconds = position // 1000
        pos_minutes, pos_seconds = divmod(pos_seconds, 60)
        pos_hours, pos_minutes = divmod(pos_minutes, 60)

        if pos_hours:
            pos_str = f"{pos_hours}:{pos_minutes:02d}:{pos_seconds:02d}"
        else:
            pos_str = f"{pos_minutes}:{pos_seconds:02d}"

        embed = create_success_embed("Seeked", f"Seeked to **{pos_str}**")
        await ctx.send(embed=embed)

    async def _load_or_update_guild_defaults(
        self,
        guild_id: int,
        *,
        volume: int | None = None,
        eq_preset: str | None = None,
        auto_pause: bool | None = None,
        autoplay: bool | None = None,
    ) -> tuple[int, str | None, bool, bool, str, bool]:
        has_updates = any(val is not None for val in (volume, eq_preset, auto_pause, autoplay))

        try:
            if not has_updates:
                async with db.get_session_context(commit=False) as session:
                    repo = PlayerSettingsRepository(session)
                    persisted = await repo.get_by_guild_id(guild_id)
                if persisted is None:
                    return 100, None, self.bot.config.music.auto_pause, True, DEFAULT_SPONSORBLOCK_MODE, False
                return (
                    persisted.default_volume,
                    persisted.default_eq_preset,
                    persisted.auto_pause,
                    persisted.autoplay,
                    persisted.sponsorblock_mode,
                    False,
                )

            async with db.get_session_context() as session:
                repo = PlayerSettingsRepository(session)
                settings = await repo.get_or_create_settings(
                    guild_id,
                    auto_pause=self.bot.config.music.auto_pause,
                )
                if volume is not None:
                    settings = await repo.set_default_volume(guild_id, volume)
                if eq_preset is not None:
                    preset_value = None if eq_preset == "none" else eq_preset
                    settings = await repo.set_default_eq_preset(guild_id, preset_value)
                if auto_pause is not None:
                    settings = await repo.set_auto_pause(guild_id, auto_pause)
                if autoplay is not None:
                    settings = await repo.set_autoplay(guild_id, autoplay)

                return (
                    settings.default_volume,
                    settings.default_eq_preset,
                    settings.auto_pause,
                    settings.autoplay,
                    settings.sponsorblock_mode,
                    True,
                )
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                raise commands.CommandError("Guild settings storage is currently unavailable.") from exc
            raise

    @commands.hybrid_group(name="settings", with_app_command=True)
    async def settings(self, ctx: commands.Context[Nameless]) -> None:
        if ctx.invoked_subcommand is None:
            await ctx.send_help(ctx.command)

    @settings.command(name="autoplay")
    @app_commands.guild_only()
    @app_commands.describe(enabled="Enable or disable autoplay for this session (omit to toggle)")
    async def settings_autoplay(self, ctx: commands.Context[Nameless], enabled: bool | None = None) -> None:
        player = await self.player_manager.get_or_create_player(ctx)

        if enabled is None:
            player.toggle_autoplay()
        else:
            player.set_autoplay(enabled)

        if player.is_autoplay_enabled:
            await player.refresh_auto_queue()

        # update the last control message if it exists
        await player.update_now_playing_embed()

        embed = create_success_embed(
            "Autoplay Updated",
            f"Autoplay mode has been {'enabled' if player.is_autoplay_enabled else 'disabled'}",
        )
        await ctx.send(embed=embed)

    @settings.command(name="autoplay_refresh")
    @app_commands.guild_only()
    async def settings_autoplay_refresh(self, ctx: commands.Context[Nameless]) -> None:
        await ctx.defer()

        player = await self.player_manager.get_or_create_player(ctx)

        if not player.is_autoplay_enabled:
            raise AutoplayDisabledError()

        if not player.current:
            embed = create_error_embed("No Track", "Need a track playing to refresh autoplay")
            await ctx.send(embed=embed)
            return

        await player.refresh_auto_queue()

        # update the last control message if it exists
        await player.update_now_playing_embed()

        embed = create_success_embed("Autoplay Refreshed", "Autoplay queue has been refreshed")
        await ctx.send(embed=embed)

    @settings.command(name="auto_disconnect")
    @app_commands.guild_only()
    @app_commands.describe(
        enabled="Enable or disable auto-disconnect (omit to toggle or infer from timeout)",
        timeout="Inactivity timeout in seconds (0 to disable)",
    )
    async def settings_auto_disconnect(
        self,
        ctx: commands.Context[Nameless],
        enabled: bool | None = None,
        timeout: int | None = None,
    ) -> None:
        if timeout is not None and timeout < 0:
            raise InvalidParameterError("timeout", f"{timeout}. Must be 0 or positive.")
        if enabled is True and timeout == 0:
            raise InvalidParameterError("timeout", "0. Timeout must be positive when enabling auto-disconnect.")

        player = await self.player_manager.get_or_create_player(ctx)
        if enabled is None and timeout is None:
            player.set_auto_disconnect(not player.is_auto_disconnect_enabled)
        elif timeout == 0:
            player.set_auto_disconnect(False, 0)
        elif enabled is False:
            player.set_auto_disconnect(False, timeout)
        else:
            player.set_auto_disconnect(True, timeout)

        if player.is_auto_disconnect_enabled:
            embed = create_success_embed(
                "Auto-Disconnect Updated",
                f"Auto-disconnect is **enabled** (timeout: **{player._auto_disconnect_timeout} seconds**)",
            )
        else:
            embed = create_success_embed(
                "Auto-Disconnect Updated",
                "Auto-disconnect has been **disabled**",
            )
        await ctx.send(embed=embed)

    @settings.command(name="defaults")
    @app_commands.guild_only()
    @app_commands.describe(
        volume="Default playback volume (0-200)",
        eq_preset="Default filter preset for new sessions ('none' clears preset)",
        auto_pause="Automatically pause when the voice channel empties",
        autoplay="Enable autoplay by default for new sessions",
    )
    async def settings_defaults(
        self,
        ctx: commands.Context[Nameless],
        volume: int | None = None,
        eq_preset: Literal[
            "none",
            "flat",
            "bassboost",
            "nightcore",
            "vaporwave",
            "lofi",
            "8d",
            "metal",
            "piano",
        ]
        | None = None,
        auto_pause: bool | None = None,
        autoplay: bool | None = None,
    ) -> None:
        if ctx.guild is None:
            raise commands.CommandError("This command can only be used in a server!")

        if volume is not None and not 0 <= volume <= 200:
            raise InvalidVolumeError(volume)

        (
            default_volume,
            default_eq_preset,
            default_auto_pause,
            default_autoplay,
            default_sponsorblock_mode,
            updated,
        ) = await self._load_or_update_guild_defaults(
            ctx.guild.id,
            volume=volume,
            eq_preset=eq_preset,
            auto_pause=auto_pause,
            autoplay=autoplay,
        )
        embed = create_guild_defaults_embed(
            default_volume=default_volume,
            default_eq_preset=default_eq_preset,
            auto_pause=default_auto_pause,
            autoplay=default_autoplay,
            sponsorblock_mode=default_sponsorblock_mode,
            updated=updated,
        )
        await ctx.send(embed=embed)

    @settings.command(name="sponsorblock")
    @app_commands.guild_only()
    @app_commands.describe(
        mode="SponsorBlock preset (off, music, strict, or custom)",
        categories="Comma-separated categories for custom mode (e.g. sponsor,selfpromo,intro)",
    )
    async def settings_sponsorblock(
        self,
        ctx: commands.Context[Nameless],
        mode: Literal["off", "music", "strict", "custom"] | None = None,
        categories: str | None = None,
    ) -> None:
        if ctx.guild is None:
            raise commands.CommandError("This command can only be used in a server!")

        guild_id = ctx.guild.id
        active_player = await self.player_manager.get_player_by_guild_id(guild_id)

        parsed_custom: tuple[str, ...] | None = None
        if categories is not None:
            raw_parts = [part.strip() for part in categories.split(",") if part.strip()]
            try:
                parsed_custom = normalize_sponsorblock_categories(raw_parts)
            except ValueError as exc:
                raise InvalidParameterError("categories", str(exc)) from exc
            if mode is None:
                mode = "custom"

        if mode is None:
            current_mode = active_player.sponsorblock_mode if active_player is not None else DEFAULT_SPONSORBLOCK_MODE
            current_categories = (
                active_player.sponsorblock_categories
                if active_player is not None
                else resolve_sponsorblock_categories(current_mode)
            )
            persisted = True
            try:
                async with db.get_session_context(commit=False) as session:
                    repo = PlayerSettingsRepository(session)
                    stored = await repo.get_by_guild_id(guild_id)
                if stored is not None:
                    current_mode = stored.sponsorblock_mode
                    current_categories = resolve_sponsorblock_categories(
                        stored.sponsorblock_mode,
                        stored.sponsorblock_categories,
                    )
            except RuntimeError as exc:
                if "not initialized" in str(exc).lower():
                    persisted = False
                else:
                    raise

            embed = create_sponsorblock_embed(
                mode=current_mode,
                categories=current_categories,
                updated=False,
                persisted=persisted,
            )
            view = SponsorBlockSettingsView(
                guild_id=guild_id,
                player=active_player,
                mode=current_mode,
                categories=current_categories,
            )
            message = await ctx.send(embed=embed, view=view)
            view.message = message
            return

        effective_categories: tuple[str, ...]
        persisted = True
        try:
            async with db.get_session_context() as session:
                repo = PlayerSettingsRepository(session)
                existing = await repo.get_by_guild_id(guild_id)
                custom_source: str | tuple[str, ...] | None = (
                    parsed_custom
                    if parsed_custom is not None
                    else (existing.sponsorblock_categories if existing is not None else None)
                )
                effective_categories = resolve_sponsorblock_categories(mode, custom_source)
                await repo.set_sponsorblock(
                    guild_id,
                    mode,
                    categories=effective_categories if (mode == "custom" and parsed_custom is not None) else None,
                )
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                raise commands.CommandError("Guild settings storage is currently unavailable.") from exc
            raise

        if active_player is not None:
            try:
                await active_player.set_sponsorblock_categories(effective_categories, mode=mode)
            except pomice.NodeRestException as exc:
                logging.warning("Failed to sync SponsorBlock categories for guild %s: %s", guild_id, exc)

        embed = create_sponsorblock_embed(
            mode=mode,
            categories=effective_categories,
            updated=True,
            persisted=persisted,
        )
        view = SponsorBlockSettingsView(
            guild_id=guild_id,
            player=active_player,
            mode=mode,
            categories=effective_categories,
        )
        message = await ctx.send(embed=embed, view=view)
        view.message = message

    async def disconnect_nodes(self) -> None:
        """Cancel any pending node connection task and disconnect active Lavalink nodes safely."""
        if self._connect_task:
            self._connect_task.cancel()
            self._connect_task = None
        with contextlib.suppress(
            aiohttp.ClientError,
            OSError,
            KeyError,
            pomice.NodeException,
            pomice.PomiceException,
        ):
            await self.node_pool.disconnect()

    @override
    async def cog_unload(self) -> None:
        await self.disconnect_nodes()
        if self.lavalink_service is not None:
            await self.lavalink_service.stop()


REQUIRES_FULL_RESTART = True


async def setup(bot: Nameless) -> None:
    lavalink_host_settings = bot.config.music.host_settings
    autostart_lavalink = lavalink_host_settings.auto_start

    lavalinks = list(bot.config.music.nodes)
    if autostart_lavalink:
        default_node = LavalinkNode(
            host="localhost",
            port=18233,
            password="youshallnotpass",  # noqa: S106  default password
            identifier="default-node",
        )
        if not any(n.identifier == default_node.identifier for n in lavalinks):
            lavalinks.append(default_node)

    service: LavalinkService | None = None
    if autostart_lavalink:
        service = LavalinkService(bot, lavalink_host_settings)
        service.start_background()
    elif not lavalinks:
        logging.warning("No lavalink nodes configured and auto-start is disabled. Music commands will not work.")

    await bot.add_cog(MusicCommands(bot, lavalink_service=service, nodes=lavalinks))
    logging.info("Enhanced music commands loaded successfully!")


async def teardown(bot: Nameless) -> None:
    # unloaded the cog first to trigger the cog_unload and
    # disconnect from lavalink nodes before we lose access to the node pool
    cog = bot.get_cog("music")
    await bot.remove_cog("music")
    logging.info("Music commands unloaded!")

    # stop background lavalink server if managed by the service
    if isinstance(cog, MusicCommands) and cog.lavalink_service is not None:
        await cog.lavalink_service.stop()
