from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, final, override

import discord
import pomice
from discord.ui import Select, View

from nameless.command.music.player.sponsorblock import (
    ALL_SPONSORBLOCK_CATEGORIES,
    SPONSORBLOCK_CATEGORY_LABELS,
    SPONSORBLOCK_MODE_DESCRIPTIONS,
    VALID_SPONSORBLOCK_MODES,
    normalize_sponsorblock_categories,
    resolve_sponsorblock_categories,
)
from nameless.command.music.ui.embeds import create_sponsorblock_embed
from nameless.db import PlayerSettingsRepository, db

if TYPE_CHECKING:
    from collections.abc import Sequence

    from nameless.command.music.player import CustomPlayer

__all__ = (
    "SponsorBlockCategoriesSelect",
    "SponsorBlockModeSelect",
    "SponsorBlockSettingsView",
)


@final
class SponsorBlockSettingsView(View):
    """Interactive view for selecting a SponsorBlock preset or custom categories."""

    def __init__(
        self,
        *,
        guild_id: int,
        player: CustomPlayer | None,
        mode: str,
        categories: Sequence[str],
        timeout: float = 180.0,
    ) -> None:
        super().__init__(timeout=timeout)
        self.guild_id = guild_id
        self.player = player
        self.mode = mode
        self.categories: tuple[str, ...] = tuple(categories)
        self.message: discord.Message | None = None

        self.mode_select = SponsorBlockModeSelect(self)
        self.categories_select = SponsorBlockCategoriesSelect(self)
        self.add_item(self.mode_select)
        self.add_item(self.categories_select)

    def refresh_selects(self) -> None:
        """Synchronize default markers across both dropdowns with current state."""
        self.mode_select.refresh_options()
        self.categories_select.refresh_options()

    async def apply_selection(
        self,
        interaction: discord.Interaction,
        *,
        mode: str,
        custom_categories: Sequence[str] | None = None,
    ) -> None:
        """Persist the selected SponsorBlock configuration, sync Lavalink, and refresh UI."""
        resolved = resolve_sponsorblock_categories(mode, custom_categories)
        persisted = True

        try:
            async with db.get_session_context() as session:
                repo = PlayerSettingsRepository(session)
                await repo.set_sponsorblock(
                    self.guild_id,
                    mode,
                    categories=resolved if mode == "custom" else None,
                )
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                persisted = False
                logging.debug(
                    "Database not initialized; SponsorBlock update for guild %s is session-only",
                    self.guild_id,
                )
            else:
                raise

        if self.player is not None:
            try:
                await self.player.set_sponsorblock_categories(resolved, mode=mode)
            except pomice.NodeRestException as exc:
                logging.warning("Failed to sync SponsorBlock settings for guild %s: %s", self.guild_id, exc)

        self.mode = mode
        self.categories = resolved
        self.refresh_selects()

        embed = create_sponsorblock_embed(
            mode=self.mode,
            categories=self.categories,
            updated=True,
            persisted=persisted,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    @override
    async def on_timeout(self) -> None:
        for item in self.children:
            if isinstance(item, Select):
                item.disabled = True
        if self.message is not None:
            with contextlib.suppress(discord.NotFound, discord.Forbidden, discord.HTTPException):
                await self.message.edit(view=self)


@final
class SponsorBlockModeSelect(Select[SponsorBlockSettingsView]):
    """Dropdown for picking a SponsorBlock preset (off, music, strict, custom)."""

    def __init__(self, parent_view: SponsorBlockSettingsView) -> None:
        self.parent_view = parent_view
        super().__init__(
            placeholder="Select SponsorBlock preset...",
            min_values=1,
            max_values=1,
            options=self._build_options(),
            custom_id="sponsorblock_mode_select",
            row=0,
        )

    def _build_options(self) -> list[discord.SelectOption]:
        return [
            discord.SelectOption(
                label=mode.capitalize(),
                value=mode,
                description=SPONSORBLOCK_MODE_DESCRIPTIONS[mode][:100],
                default=(self.parent_view.mode == mode),
            )
            for mode in VALID_SPONSORBLOCK_MODES
        ]

    def refresh_options(self) -> None:
        self.options = self._build_options()

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        selected_mode = self.values[0]
        custom_cats = self.parent_view.categories if selected_mode == "custom" else None
        await self.parent_view.apply_selection(
            interaction,
            mode=selected_mode,
            custom_categories=custom_cats,
        )


@final
class SponsorBlockCategoriesSelect(Select[SponsorBlockSettingsView]):
    """Multi-select dropdown for choosing custom SponsorBlock categories."""

    def __init__(self, parent_view: SponsorBlockSettingsView) -> None:
        self.parent_view = parent_view
        super().__init__(
            placeholder="Select custom categories to skip (0 = off)...",
            min_values=0,
            max_values=len(ALL_SPONSORBLOCK_CATEGORIES),
            options=self._build_options(),
            custom_id="sponsorblock_categories_select",
            row=1,
        )

    def _build_options(self) -> list[discord.SelectOption]:
        active = set(self.parent_view.categories)
        options: list[discord.SelectOption] = []
        for category in ALL_SPONSORBLOCK_CATEGORIES:
            label, description = SPONSORBLOCK_CATEGORY_LABELS[category]
            options.append(
                discord.SelectOption(
                    label=label,
                    value=category,
                    description=description[:100],
                    default=(category in active),
                )
            )
        return options

    def refresh_options(self) -> None:
        self.options = self._build_options()

    @override
    async def callback(self, interaction: discord.Interaction) -> None:
        selected = normalize_sponsorblock_categories(self.values)
        effective_mode = "custom" if selected else "off"
        await self.parent_view.apply_selection(
            interaction,
            mode=effective_mode,
            custom_categories=selected,
        )
