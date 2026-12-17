from __future__ import annotations

import contextlib
import logging
import time
from typing import TYPE_CHECKING, Any, cast

import discord
import pomice
from discord.ext import commands
from discord.utils import escape_markdown

from nameless.command.music.cog._base import MusicCogBase
from nameless.command.music.errors import summarize_playback_exception
from nameless.command.music.exceptions import AutoplayPopulateError, MusicError
from nameless.command.music.player import CustomPlayer
from nameless.command.music.ui.embeds import (
    create_error_embed,
    create_error_embed_from_exception,
    create_info_embed,
    create_now_playing_embed,
    format_duration,
)
from nameless.db import MusicStatsRepository, db

if TYPE_CHECKING:
    from nameless.command.music.player import SponsorBlockSegment, TrackChapter

__all__ = ["MusicListenersMixin"]


def _unwrap_command_error(error: Exception) -> Exception:
    current: Exception = error
    seen: set[int] = {id(current)}
    while True:
        nested = getattr(current, "original", None)
        if not isinstance(nested, Exception) or id(nested) in seen:
            return current
        seen.add(id(nested))
        current = nested


class MusicListenersMixin(MusicCogBase):
    def _get_webradio_cog(self) -> object | None:
        bot = getattr(self, "bot", None)
        if bot is None or getattr(bot, "is_shutting_down", False) is True:
            return None
        try:
            return bot.get_cog("webradio")
        except AttributeError:
            return None

    async def _sync_webradio(
        self,
        player: CustomPlayer,
        *,
        event_name: str = "state",
        sync_filter: bool = False,
    ) -> None:
        cog = self._get_webradio_cog()
        if cog is None:
            return
        if sync_filter:
            sync_filter_fn = getattr(cog, "sync_player_filter", None)
            if callable(sync_filter_fn):
                try:
                    await cast("Any", sync_filter_fn(player))
                except Exception as exc:
                    logging.warning("Failed to sync LavaRadio filter for guild %s: %s", player.guild.id, exc)
        sync_state_fn = getattr(cog, "sync_player_state", None)
        if callable(sync_state_fn):
            sync_state_fn(player, event_name=event_name)

    async def _clear_webradio(self, guild_id: int) -> None:
        cog = self._get_webradio_cog()
        if cog is None:
            return
        disconnect_fn = getattr(cog, "handle_player_disconnected", None)
        if callable(disconnect_fn):
            try:
                await cast("Any", disconnect_fn(guild_id))
                return
            except Exception as exc:
                logging.warning("Failed to reset WebRadio state on disconnect for guild %s: %s", guild_id, exc)
        clear_fn = getattr(cog, "clear_guild_state", None)
        if callable(clear_fn):
            clear_fn(guild_id)

    async def _update_station_status(self, player: CustomPlayer) -> None:
        cog = self._get_webradio_cog()
        if cog is None:
            return
        update_fn = getattr(cog, "update_station_status_message", None)
        if callable(update_fn):
            with contextlib.suppress(Exception):
                await cast("Any", update_fn(player))

    async def _handle_station_queue_exhausted(self, player: CustomPlayer) -> bool:
        cog = self._get_webradio_cog()
        if cog is None:
            return False
        reseed_fn = getattr(cog, "handle_station_queue_exhausted", None)
        if callable(reseed_fn):
            try:
                result = await cast("Any", reseed_fn(player))
                return result is True
            except Exception as exc:
                logging.warning(
                    "Failed to reseed 24/7 station for guild %s: %s",
                    player.guild.id if getattr(player, "guild", None) else "Unknown",
                    exc,
                )
        return False

    async def _sync_player_snapshot(self, player: CustomPlayer) -> None:
        if getattr(self.bot, "is_shutting_down", False) is True:
            return
        try:
            await self.player_manager.persist_player_snapshot(player)
        except Exception as exc:
            guild_id = player.guild.id if getattr(player, "guild", None) else "Unknown"
            logging.warning("Failed to persist playback snapshot for guild %s: %s", guild_id, exc)
        await self._sync_webradio(player, event_name="queue")

    async def _clear_guild_snapshot(self, guild_id: int) -> None:
        if getattr(self.bot, "is_shutting_down", False) is True:
            return
        try:
            await self.player_manager.delete_persisted_snapshot(guild_id)
        except Exception as exc:
            logging.warning("Failed to clear playback snapshot for guild %s: %s", guild_id, exc)

    async def _clear_player_snapshot(self, player: CustomPlayer) -> None:
        guild = getattr(player, "guild", None)
        if guild is None:
            return
        await self._clear_guild_snapshot(guild.id)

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
    async def on_pomice_track_start(self, player: CustomPlayer, track: pomice.Track) -> None:
        player.cancel_disconnect_timer()
        # chapters and SponsorBlock skip stats are reset in CustomPlayer.play() and on_pomice_track_end()
        # because sponsorblock-plugin emits ChaptersLoaded / early SegmentSkipped before TrackStartEvent
        await self._record_track_play_event(player, track)
        queue = getattr(player, "queue", None)
        if getattr(queue, "loop_mode", None) != pomice.LoopMode.TRACK:
            record_history = getattr(player, "record_history_track", None)
            if callable(record_history):
                record_history(track)
        await self._sync_player_snapshot(player)
        await self._sync_webradio(player, event_name="nowplaying", sync_filter=True)
        await self._update_station_status(player)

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
    async def on_pomice_track_end(self, player: CustomPlayer, track: pomice.Track, reason: str) -> None:
        logging.info(
            "Track ended in guild %s, reason: %s, track_title: %s",
            player.guild.id if player.guild else "Unknown",
            reason,
            track.title,
        )
        reason = reason.lower()
        if reason == "finished" and isinstance(player, CustomPlayer):
            player._consecutive_standby_exceptions = 0
        if reason != "replaced":
            player.reset_sponsorblock_stats()
            player.reset_chapters()
        # https://lavalink.dev/api/websocket.html#track-end-reason
        # https://github.com/lavalink-devs/Lavalink/blob/71cde9161ffd4fdbeba99e0f2d8d766904056926/protocol/src/commonMain/kotlin/dev/arbjerg/lavalink/protocol/v4/messages.kt#L164-L200
        node_players = getattr(getattr(player, "_node", None), "_players", None)
        is_dead_on_node = isinstance(node_players, dict) and getattr(player, "is_dead", False) is True
        is_stopping_player = getattr(player, "_is_destroying", False) is True or is_dead_on_node
        if reason in ("finished", "loadfailed", "stopped", "cleanup") and not is_stopping_player:
            was_idle_sleeping = (
                isinstance(player, CustomPlayer)
                and getattr(player, "_auto_paused_by_empty_vc", False) is True
                and player.get_effective_listener_count() == 0
            )
            if reason == "cleanup" and (
                was_idle_sleeping
                or (getattr(player, "_paused", None) is True and player.get_effective_listener_count() == 0)
            ):
                # avoid a 70s cleanup-advance-repause loop while waiting with zero listeners
                logging.info(
                    "Skipping track advance after cleanup while idle-paused in guild %s",
                    player.guild.id if player.guild else "Unknown",
                )
                player._auto_paused_by_empty_vc = False
                player._idle_paused_at = None
                if player.current is None and player.queue.is_empty:
                    await self._clear_player_snapshot(player)
                await self._sync_webradio(player, event_name="state")
                await self._update_station_status(player)
                return
            try:
                await player.do_next()
            except AutoplayPopulateError:
                if not await self._handle_station_queue_exhausted(player):
                    raise
            if player.current is None and player.queue.is_empty:
                await self._handle_station_queue_exhausted(player)
            if was_idle_sleeping and player.current is not None and player.get_effective_listener_count() == 0:
                if getattr(player, "_paused", None) is not True or not player.is_paused:
                    await player.set_pause(True)
                player._auto_paused_by_empty_vc = True
                player._idle_paused_at = time.monotonic()
            if player.current is None and player.queue.is_empty:
                await self._clear_player_snapshot(player)
        await self._sync_webradio(player, event_name="state")
        await self._update_station_status(player)

    @commands.Cog.listener()
    async def on_pomice_track_stuck(self, player: CustomPlayer, track: pomice.Track, _threshold: int) -> None:
        logging.warning("Track stuck: %s in guild %s", track.title, player.guild.id if player.guild else "Unknown")

    @commands.Cog.listener()
    async def on_pomice_track_exception(
        self,
        player: CustomPlayer,
        track: pomice.Track,
        exception: dict[str, str],
    ) -> None:
        logging.error(
            "Track exception: %s in guild %s - %s",
            track.title,
            player.guild.id if player.guild else "Unknown",
            "\n\t".join(f"{k}={v}" for k, v in exception.items()),
        )

        web_cog = self._get_webradio_cog()
        recover_fn = getattr(web_cog, "recover_stale_track_exception", None)
        if callable(recover_fn):
            try:
                recovered = await cast("Any", recover_fn(player, track))
                if recovered is True:
                    return
            except Exception as exc:
                logging.warning("Stale-track wake recovery failed: %s", exc)

        if (
            isinstance(player, CustomPlayer)
            and getattr(player, "_auto_paused_by_empty_vc", False) is True
            and player.get_effective_listener_count() == 0
            and not getattr(player, "_is_destroying", False)
            and getattr(player, "_consecutive_standby_exceptions", 0) < 5
        ):
            player._consecutive_standby_exceptions = getattr(player, "_consecutive_standby_exceptions", 0) + 1
            logging.info(
                "Skipping unplayable track %s after exception while idle-paused in guild %s (%d/5)",
                track.title,
                player.guild.id if player.guild else "Unknown",
                player._consecutive_standby_exceptions,
            )
            try:
                await player.do_next()
            except AutoplayPopulateError:
                await self._handle_station_queue_exhausted(player)
            if player.current is None and player.queue.is_empty:
                await self._handle_station_queue_exhausted(player)
            if player.current is not None and player.get_effective_listener_count() == 0:
                if getattr(player, "_paused", None) is not True or not player.is_paused:
                    await player.set_pause(True)
                player._auto_paused_by_empty_vc = True
                player._idle_paused_at = time.monotonic()
            await self._sync_webradio(player, event_name="state")
            await self._update_station_status(player)
            return

        is_station_fn = getattr(web_cog, "is_station_guild", None)
        mode_fn = getattr(web_cog, "get_station_status_mode", None)
        guild_id = player.guild.id if getattr(player, "guild", None) else None
        if (
            guild_id is not None
            and callable(is_station_fn)
            and is_station_fn(guild_id) is True
            and callable(mode_fn)
            and mode_fn(guild_id) == "silent"
        ):
            return

        summary, should_disable_controls = summarize_playback_exception(exception)
        raw_title = getattr(track, "title", None)
        track_label = f"**{escape_markdown(str(raw_title))}**" if raw_title else "track"
        embed = create_error_embed("Playback Error", f"Failed to play {track_label}: {summary}")
        await player.send_to_trigger_channel(embed=embed, make_controller=False)
        if should_disable_controls:
            await player.disable_last_control_view()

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
        await self._sync_webradio(player, event_name="state")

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
        await self._sync_webradio(player, event_name="chapter")

    async def _destroy_player_safely(self, player: CustomPlayer, *, clear_persisted: bool = True) -> bool:
        if getattr(player, "_is_destroying", False) is True:
            return False
        player._is_destroying = True
        player.cancel_disconnect_timer()
        with contextlib.suppress(KeyError):
            await player.destroy()
        if getattr(player, "guild", None) is not None:
            await self._clear_webradio(player.guild.id)
        if clear_persisted:
            await self._clear_player_snapshot(player)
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
                await self._destroy_player_safely(player, clear_persisted=False)
                await self.player_manager.reconnect_player(
                    guild,
                    voice_channel,
                    auto_pause_enabled=auto_pause_enabled,
                )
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
    ) -> None:
        if not member.guild:
            return

        if self.bot.user is None:
            return

        player = await self.player_manager.get_player_by_guild_id(member.guild.id)

        if member.id == self.bot.user.id:
            web_cog = self._get_webradio_cog()
            if not after.channel:
                if player is not None and await self._destroy_player_safely(player):
                    embed = create_info_embed("Disconnected", "I have been disconnected from the voice channel.")
                    await player.send_to_trigger_channel(embed=embed, make_controller=False)
                else:
                    await self._clear_guild_snapshot(member.guild.id)
                    schedule_fn = getattr(web_cog, "schedule_station_reconnect", None)
                    if callable(schedule_fn):
                        schedule_fn(member.guild.id)
            else:
                clear_fn = getattr(web_cog, "clear_station_manual_disconnect", None)
                if callable(clear_fn):
                    clear_fn(member.guild.id)
            return

        if not player:
            return

        if not isinstance(player.channel, (discord.VoiceChannel, discord.StageChannel)):
            return

        bot_channel = player.channel
        if bot_channel not in (before.channel, after.channel):
            return

        human_members = [m for m in bot_channel.members if not m.bot]
        web_cog = self._get_webradio_cog()
        is_enabled_fn = getattr(web_cog, "is_guild_enabled", None)
        webradio_enabled = callable(is_enabled_fn) and (is_enabled_fn(member.guild.id) is True)

        if not webradio_enabled:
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
                    await self._sync_player_snapshot(player)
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
                    await self._sync_player_snapshot(player)
            return

        effective_listeners = len(human_members) + player.get_web_listener_count()
        if effective_listeners == 0:
            schedule_fn = getattr(web_cog, "schedule_idle_pause", None)
            if callable(schedule_fn):
                await cast("Any", schedule_fn(player))
        else:
            player.cancel_idle_pause_timer()
            player.cancel_disconnect_timer()
            if human_members:
                if player._auto_paused_by_empty_vc and player.is_paused:
                    wake_fn = getattr(web_cog, "wake_player", None)
                    if callable(wake_fn):
                        await cast("Any", wake_fn(player, reason="vc_join"))
                elif player.current is None:
                    resume_idle_fn = getattr(web_cog, "resume_idle_station_if_needed", None)
                    if callable(resume_idle_fn):
                        await cast("Any", resume_idle_fn(player))
        await self._update_station_status(player)

    async def _handle_cog_after_invoke(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None or ctx.command_failed:
            return
        if getattr(self.bot, "is_shutting_down", False) is True:
            return

        voice_client = ctx.guild.voice_client
        if isinstance(voice_client, CustomPlayer):
            await self._sync_player_snapshot(voice_client)
        else:
            await self.player_manager.delete_persisted_snapshot(ctx.guild.id)

    async def _handle_cog_command_error(self, ctx: commands.Context[Any], error: Exception) -> None:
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
