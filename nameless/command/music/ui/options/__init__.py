from __future__ import annotations

from typing import TYPE_CHECKING, final, override

import discord
from discord.ui import Select, View

from nameless.command.music.player.presets import PRESETS
from nameless.command.music.ui.embeds import create_eq_preview_embed, create_sponsorblock_embed
from nameless.command.music.ui.options.chapters import MAX_CHAPTER_OPTIONS, ChapterSelectView
from nameless.command.music.ui.options.eq import EQSettingsView
from nameless.command.music.ui.options.general import GeneralSettingsModal
from nameless.command.music.ui.options.sponsorblock import SponsorBlockSettingsView

__all__ = (
    "ChapterSelectView",
    "EQSettingsView",
    "GeneralSettingsModal",
    "PlayerOptionsMenuView",
    "PresetSelectView",
    "SponsorBlockSettingsView",
)

if TYPE_CHECKING:
    from nameless.command.music.player import CustomPlayer


@final
class PlayerOptionsMenuView(View):
    def __init__(self, player: CustomPlayer, timeout: float = 180.0):
        super().__init__(timeout=timeout)
        self.player = player
        self.add_item(PlayerOptionsSelect(player))

    @override
    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Select):
                item.disabled = True


@final
class PlayerOptionsSelect(Select[PlayerOptionsMenuView]):
    def __init__(self, player: CustomPlayer):
        self.player = player

        autoplay_status = "ON" if player.is_autoplay_enabled else "OFF"
        autoplay_emoji = "✅" if player.is_autoplay_enabled else "❌"

        options = [
            discord.SelectOption(
                label="General Settings",
                value="general",
                description="Adjust Volume and Speed",
                emoji="🎛️",
            ),
            discord.SelectOption(
                label=f"Toggle Autoplay ({autoplay_status})",
                value="autoplay",
                description=f"Currently {autoplay_status} - Click to toggle",
                emoji=autoplay_emoji,
            ),
            discord.SelectOption(
                label="EQ Settings",
                value="eq",
                description="Audio equalizer settings",
                emoji="🎚️",
            ),
            discord.SelectOption(
                label="Filter Presets",
                value="presets",
                description="Apply audio presets (Bassboost, Nightcore, etc.)",
                emoji="✨",
            ),
            discord.SelectOption(
                label=f"SponsorBlock ({player.sponsorblock_mode})",
                value="sponsorblock",
                description="Configure SponsorBlock presets and categories",
                emoji="⏭️",
            ),
        ]

        if player.chapters:
            options.append(
                discord.SelectOption(
                    label=f"Chapters ({len(player.chapters)})",
                    value="chapters",
                    description="Jump to a chapter in the current track",
                    emoji="📑",
                )
            )

        super().__init__(
            placeholder="Choose a setting to configure...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="player_options_select",
        )

    @override
    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]

        if selected == "general":
            modal = GeneralSettingsModal(self.player)
            await interaction.response.send_modal(modal)

        elif selected == "autoplay":
            await interaction.response.defer(ephemeral=True)

            self.player.toggle_autoplay()

            autoplay_status = "ON" if self.player.is_autoplay_enabled else "OFF"
            autoplay_emoji = "✅" if self.player.is_autoplay_enabled else "❌"

            self.options[1].label = f"Toggle Autoplay ({autoplay_status})"
            self.options[1].description = f"Currently {autoplay_status} - Click to toggle"
            self.options[1].emoji = autoplay_emoji

            status = "enabled" if self.player.is_autoplay_enabled else "disabled"
            await interaction.followup.send(f"🔄 Autoplay {status}", ephemeral=True)

            if interaction.message:
                await interaction.message.edit(view=self.view)
            await self.player.update_now_playing_embed(user=interaction.user)

        elif selected == "eq":
            embed = create_eq_preview_embed(self.player)
            view = EQSettingsView(self.player)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()

        elif selected == "presets":
            embed = discord.Embed(
                title="✨ Filter Presets",
                description="Choose an audio filter preset from the dropdown below to apply.",
                color=discord.Color.blue(),
            )
            view = PresetSelectView(self.player)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()

        elif selected == "sponsorblock":
            embed = create_sponsorblock_embed(
                mode=self.player.sponsorblock_mode,
                categories=self.player.sponsorblock_categories,
            )
            view = SponsorBlockSettingsView(
                guild_id=self.player.guild.id,
                player=self.player,
                mode=self.player.sponsorblock_mode,
                categories=self.player.sponsorblock_categories,
            )
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()

        elif selected == "chapters":
            if not self.player.chapters:
                await interaction.response.send_message(
                    "No chapters are available for the current track.",
                    ephemeral=True,
                )
                return

            active_name = self.player.current_chapter.name if self.player.current_chapter else "None"
            embed = discord.Embed(
                title="📑 Track Chapters",
                description=f"Current chapter: **{active_name}**\nChoose a chapter below to jump directly to it.",
                color=discord.Color.blue(),
            )
            if len(self.player.chapters) > MAX_CHAPTER_OPTIONS:
                embed.set_footer(text=f"Showing first {MAX_CHAPTER_OPTIONS} of {len(self.player.chapters)} chapters.")
            view = ChapterSelectView(self.player)
            await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()


@final
class PresetSelectView(View):
    def __init__(self, player: CustomPlayer, timeout: float = 180.0):
        super().__init__(timeout=timeout)
        self.player = player
        self.message: discord.Message | None = None
        self.add_item(PresetSelect(player, self))

    @override
    async def on_timeout(self):
        for item in self.children:
            if isinstance(item, Select):
                item.disabled = True


@final
class PresetSelect(Select[PresetSelectView]):
    def __init__(self, player: CustomPlayer, parent_view: PresetSelectView):
        self.player = player
        self.parent_view = parent_view

        options = [
            discord.SelectOption(
                label=preset.name.capitalize(),
                value=preset.name,
                description=preset.description[:100],
                emoji="🎵",
            )
            for preset in PRESETS.values()
        ]

        super().__init__(
            placeholder="Select a filter preset to apply...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="filter_preset_select",
        )

    @override
    async def callback(self, interaction: discord.Interaction):
        selected = self.values[0]
        await interaction.response.defer(ephemeral=True)

        applied = await self.player.apply_preset(selected)
        embed = discord.Embed(
            title="✨ Filter Preset Applied",
            description=f"Preset **{applied.name}** active\n{applied.description}",
            color=discord.Color.green(),
        )
        await interaction.followup.send(embed=embed, ephemeral=True)
        await self.player.update_now_playing_embed(user=interaction.user)
