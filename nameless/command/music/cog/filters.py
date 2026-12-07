"""Audio filter and equalizer commands for the music cog."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from discord import app_commands
from discord.ext import commands

from nameless.command.music.cog._base import MusicCogBase
from nameless.command.music.ui.embeds import create_eq_preview_embed, create_error_embed, create_success_embed
from nameless.command.music.ui.options import EQSettingsView

if TYPE_CHECKING:
    from nameless.nameless import Nameless

__all__ = ["MusicFiltersMixin"]


class MusicFiltersMixin(MusicCogBase):
    """Equalizer, preset, speed, and Pomice DSP filter commands under ``/music filter``."""

    @commands.hybrid_group(name="filter", with_app_command=True)
    async def filter(self, ctx: commands.Context[Nameless]) -> None:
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
