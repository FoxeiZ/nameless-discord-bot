"""Queue management commands for the music cog."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import discord
import pomice
from discord import app_commands
from discord.ext import commands

from nameless.command.music.cog._base import MusicCogBase
from nameless.command.music.exceptions import EmptyQueueError, InvalidPositionError
from nameless.command.music.ui.embeds import create_info_embed, create_queue_embed, create_success_embed
from nameless.custom.ui import NamelessPaginatedView

if TYPE_CHECKING:
    from nameless.nameless import Nameless

__all__ = ["MusicQueueMixin"]


class MusicQueueMixin(MusicCogBase):
    """Queue inspection, ordering, looping, and export commands."""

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

        await player.update_now_playing_embed()

        embed = create_success_embed("Loop Mode Changed", f"Loop mode set to **{mode or 'Off'}**")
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
