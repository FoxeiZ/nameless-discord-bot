"""Core playback, voice connection, info, and telemetry commands for the music cog."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import sys
from typing import TYPE_CHECKING, Any, Literal, cast

import discord
import pomice
from discord import app_commands
from discord.ext import commands

from nameless.command.music.cog._base import MusicCogBase
from nameless.command.music.exceptions import (
    EmptyQueueError,
    InvalidVolumeError,
    NoTracksFoundError,
    TrackLoadFailedError,
    TrackNotSeekableError,
)
from nameless.command.music.telemetry import collect_node_telemetry
from nameless.command.music.ui.embeds import (
    create_added_embed,
    create_error_embed,
    create_info_embed,
    create_listening_stats_embed,
    create_music_overview_embed,
    create_node_stats_embed,
    create_now_playing_embed,
    create_playlist_embed,
    create_success_embed,
    format_duration,
)
from nameless.command.music.ui.views import NodeTelemetryView
from nameless.command.music.ui.vote_skip import VoteSkipView
from nameless.db import MusicStatsRepository, db

if TYPE_CHECKING:
    from nameless.command.music.player import CustomPlayer
    from nameless.nameless import Nameless

__all__ = ["MusicPlaybackMixin"]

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


class MusicPlaybackMixin(MusicCogBase):
    """Core playback, search, volume, seek, info, history, and stats commands."""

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

        history_text = [f"{i}. **{track.title}**" for i, track in enumerate(iter(player.history), 1)]
        embed = discord.Embed(title="Recently Played", description="\n".join(history_text), color=discord.Color.blue())
        await ctx.send(embed=embed)

    async def _collect_telemetry_and_gateway(self) -> tuple[list[Any], float | None]:
        nodes = list(self.node_pool.nodes.values())
        collect_fn = getattr(
            sys.modules.get("nameless.command.music"), "collect_node_telemetry", collect_node_telemetry
        )
        snapshots = list(await asyncio.gather(*(collect_fn(node) for node in nodes))) if nodes else []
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

    @commands.hybrid_command()
    @app_commands.guild_only()
    @app_commands.describe(volume="Volume level (0-200)")
    async def volume(self, ctx: commands.Context[Nameless], volume: int) -> None:
        if not 0 <= volume <= 200:
            raise InvalidVolumeError(volume)

        player = await self.player_manager.get_or_create_player(ctx)
        await player.set_volume(volume)

        await player.update_now_playing_embed()

        embed = create_success_embed("Volume Changed", f"Volume set to **{volume}%**")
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
