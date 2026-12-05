from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, final, override

import discord
from discord.ui import Select, View
from discord.utils import escape_markdown

from nameless.command.music.ui.embeds import format_duration

if TYPE_CHECKING:
    from nameless.command.music.player import CustomPlayer, TrackChapter

__all__ = ("ChapterSelect", "ChapterSelectView", "build_chapters_embed")

MAX_CHAPTER_OPTIONS = 25


def build_chapters_embed(player: CustomPlayer) -> discord.Embed:
    """Build the Track Chapters embed showing the active chapter and cap notice."""
    active_name = escape_markdown(player.current_chapter.name) if player.current_chapter else "None"
    embed = discord.Embed(
        title="📑 Track Chapters",
        description=f"Current chapter: **{active_name}**\nChoose a chapter below to jump directly to it.",
        color=discord.Color.blue(),
    )
    if len(player.chapters) > MAX_CHAPTER_OPTIONS:
        embed.set_footer(text=f"Showing first {MAX_CHAPTER_OPTIONS} of {len(player.chapters)} chapters.")
    return embed


@final
class ChapterSelectView(View):
    """Interactive dropdown view for jumping to YouTube chapters in the current track."""

    def __init__(self, player: CustomPlayer, timeout: float = 180.0) -> None:
        super().__init__(timeout=timeout)
        self.player = player
        self.message: discord.Message | None = None
        self.chapter_select = ChapterSelect(player, self)
        self.add_item(self.chapter_select)

    @override
    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, Select):
                item.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.message.edit(view=self)


@final
class ChapterSelect(Select[ChapterSelectView]):
    """Select menu listing loaded YouTube chapters for immediate seeking."""

    def __init__(self, player: CustomPlayer, parent_view: ChapterSelectView) -> None:
        self.player = player
        self.parent_view = parent_view
        self._chapters: tuple[TrackChapter, ...] = player.chapters[:MAX_CHAPTER_OPTIONS]
        super().__init__(
            placeholder="Select a chapter to jump to...",
            min_values=1,
            max_values=1,
            options=self._build_options(),
            custom_id="chapter_jump_select",
        )

    def _build_options(self) -> list[discord.SelectOption]:
        active = self.player.current_chapter
        options: list[discord.SelectOption] = []
        for idx, chapter in enumerate(self._chapters):
            start_fmt = format_duration(chapter.start)
            end_fmt = format_duration(chapter.end)
            options.append(
                discord.SelectOption(
                    label=chapter.name[:100],
                    value=str(idx),
                    description=f"{start_fmt} - {end_fmt}"[:100],
                    emoji="📑",
                    default=(active == chapter),
                )
            )
        return options

    def refresh_options(self) -> None:
        self.options = self._build_options()

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)

        current = self.player.current
        if current is None:
            await interaction.followup.send("No track is currently playing.", ephemeral=True)
            return
        if not current.is_seekable:
            await interaction.followup.send("This track cannot be seeked.", ephemeral=True)
            return

        selected_idx = int(self.values[0])
        if not 0 <= selected_idx < len(self._chapters):
            await interaction.followup.send("Selected chapter is no longer available.", ephemeral=True)
            return

        chapter = self._chapters[selected_idx]
        await self.player.seek(chapter.start)
        self.player.set_current_chapter(chapter)
        self.refresh_options()

        await interaction.followup.send(
            f"📑 Jumped to **{escape_markdown(chapter.name)}** (`{format_duration(chapter.start)}`)",
            ephemeral=True,
        )
        if self.parent_view.message is not None:
            with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.parent_view.message.edit(
                    embed=build_chapters_embed(self.player),
                    view=self.parent_view,
                )
        await self.player.update_now_playing_embed(user=interaction.user)
