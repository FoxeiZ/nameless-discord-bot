from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Self, final, override

import discord
import pomice
from discord.ui import Button, View

from nameless.command.music.snapshots import delete_persisted_snapshot
from nameless.command.music.ui.options import PlayerOptionsMenuView

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from ..player import CustomPlayer


@final
class MusicControlView(View):
    def __init__(self, player: CustomPlayer, timeout: int = 300):
        super().__init__(timeout=timeout)
        self.player = player
        self.pause_resume_button = None

        self.update_buttons()

    def update_buttons(self):
        if self.pause_resume_button:
            self.pause_resume_button.emoji = "▶️" if self.player.is_paused else "⏸️"
            self.pause_resume_button.label = "Resume" if self.player.is_paused else "Pause"

        loop_button = discord.utils.get(self.children, custom_id="loop")
        if isinstance(loop_button, Button):
            if self.player.queue.loop_mode == pomice.LoopMode.TRACK:
                loop_button.emoji = "🔂"
                loop_button.style = discord.ButtonStyle.primary
            elif self.player.queue.loop_mode == pomice.LoopMode.QUEUE:
                loop_button.emoji = "🔁"
                loop_button.style = discord.ButtonStyle.primary
            else:
                loop_button.emoji = "🔄"
                loop_button.style = discord.ButtonStyle.secondary

        has_track = self.player.current is not None
        for item in self.children:
            if isinstance(item, Button) and item.custom_id not in ["disconnect", "options"]:
                item.disabled = not has_track

    @discord.ui.button(label="Previous", emoji="⏮️", style=discord.ButtonStyle.secondary, custom_id="previous")
    async def previous(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer()
        await interaction.followup.send("⏮️ Previous track feature not implemented yet", ephemeral=True)
        if interaction.message:
            await self.player.update_now_playing_embed(interaction.message, interaction.user)

    @discord.ui.button(label="Pause", emoji="⏸️", style=discord.ButtonStyle.primary, custom_id="pause_resume")
    async def pause_resume(self, interaction: discord.Interaction, button: Button[Self]):
        await interaction.response.defer()

        if self.player.is_paused:
            await self.player.set_pause(False)
        else:
            await self.player.set_pause(True)

        self.pause_resume_button = button
        self.update_buttons()
        if interaction.message:
            await self.player.update_now_playing_embed(interaction.message, interaction.user)

    @discord.ui.button(label="Skip", emoji="⏭️", style=discord.ButtonStyle.secondary, custom_id="skip")
    async def skip(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer()
        await self.player.stop()
        # await interaction.followup.send("⏭️ Skipped track", ephemeral=True)

    @discord.ui.button(label="Loop", emoji="🔄", style=discord.ButtonStyle.secondary, custom_id="loop")
    async def loop(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer()

        if self.player.queue.loop_mode is None:
            self.player.queue.set_loop_mode(pomice.LoopMode.TRACK)
            mode = "Track"
        elif self.player.queue.loop_mode == pomice.LoopMode.TRACK:
            self.player.queue.set_loop_mode(pomice.LoopMode.QUEUE)
            mode = "Queue"
        else:
            self.player.queue.disable_loop()
            mode = "Off"

        self.update_buttons()
        if interaction.message:
            await self.player.update_now_playing_embed(interaction.message, interaction.user)
        await interaction.followup.send(f"🔄 Loop mode set to **{mode}**", ephemeral=True)

    @discord.ui.button(label="Shuffle", emoji="🔀", style=discord.ButtonStyle.secondary, custom_id="shuffle", row=1)
    async def shuffle(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer(ephemeral=True)

        if not self.player.queue:
            await interaction.followup.send("❌ Queue is empty", ephemeral=True)
            return

        self.player.queue.shuffle()
        await interaction.followup.send("🔀 Queue shuffled", ephemeral=True)

    @discord.ui.button(label="Options", emoji="⚙️", style=discord.ButtonStyle.secondary, custom_id="options", row=1)
    async def show_options(self, interaction: discord.Interaction, _: Button[Self]):
        menu_view = PlayerOptionsMenuView(self.player)
        embed = discord.Embed(
            title="⚙️ Player Options",
            description="Choose an option below to configure the player.",
            color=discord.Color.blue(),
        )
        await interaction.response.send_message(embed=embed, view=menu_view, ephemeral=True)

    @discord.ui.button(
        label="Refresh Auto-Queue",
        emoji="🦊",
        style=discord.ButtonStyle.secondary,
        custom_id="refresh_auto_queue",
        row=1,
    )
    async def refresh_auto_queue(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer(ephemeral=True)
        await self.player.refresh_auto_queue(replace=True, track=self.player.current)
        if interaction.message:
            await self.player.update_now_playing_embed(interaction.message, interaction.user)

    @discord.ui.button(label="Disconnect", emoji="🔌", style=discord.ButtonStyle.danger, custom_id="disconnect", row=1)
    async def disconnect(self, interaction: discord.Interaction, _: Button[Self]):
        await interaction.response.defer(ephemeral=True)
        guild = getattr(self.player, "guild", None)
        await self.player.destroy()
        if guild is not None:
            await delete_persisted_snapshot(guild.id)
        await interaction.followup.send("👋 Disconnected from voice channel", ephemeral=True)
        self.stop()

    @override
    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True


@final
class VolumeModal(discord.ui.Modal):
    def __init__(self, player: CustomPlayer):
        super().__init__(title="Set Volume")
        self.player = player

        self.volume_input = discord.ui.TextInput[MusicControlView](
            label="Volume (0-200)",
            placeholder="Enter volume level...",
            min_length=1,
            max_length=3,
        )

    @override
    async def on_submit(self, interaction: discord.Interaction):
        try:
            volume = int(self.volume_input.value)
            if not 0 <= volume <= 200:
                await interaction.response.send_message("❌ Volume must be between 0 and 200", ephemeral=True)
                return

            await self.player.set_volume(volume)
            await interaction.response.send_message(f"🔊 Volume set to {volume}%", ephemeral=True)
        except ValueError:
            await interaction.response.send_message("❌ Please enter a valid number", ephemeral=True)


@final
class ConfirmationView(View):
    def __init__(self, timeout: int = 60):
        super().__init__(timeout=timeout)
        self.result = None

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm(self, interaction: discord.Interaction, _: Button[Self]):
        self.result = True
        await interaction.response.defer()
        self.stop()

    @discord.ui.button(label="No", style=discord.ButtonStyle.danger, emoji="❌")
    async def cancel(self, interaction: discord.Interaction, _: Button[Self]):
        self.result = False
        await interaction.response.defer()
        self.stop()


@final
class NodeTelemetryView(View):
    """Interactive telemetry view providing a live Refresh button."""

    def __init__(
        self,
        refresh_callback: Callable[[], Awaitable[discord.Embed]],
        *,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self._refresh_callback = refresh_callback
        self.message: discord.Message | None = None

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        style=discord.ButtonStyle.secondary,
        custom_id="node_stats_refresh",
    )
    async def refresh(self, interaction: discord.Interaction, _: Button[Self]) -> None:
        await interaction.response.defer()
        embed = await self._refresh_callback()
        await interaction.edit_original_response(embed=embed, view=self)

    @override
    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, Button):
                item.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.message.edit(view=self)
