"""Guild and session settings commands for the music cog."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

import pomice
from discord import app_commands
from discord.ext import commands

from nameless.command.music.cog._base import MusicCogBase
from nameless.command.music.exceptions import (
    AutoplayDisabledError,
    InvalidParameterError,
    InvalidVolumeError,
)
from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    normalize_sponsorblock_categories,
    resolve_sponsorblock_categories,
)
from nameless.command.music.ui.embeds import (
    create_error_embed,
    create_guild_defaults_embed,
    create_sponsorblock_embed,
    create_success_embed,
)
from nameless.command.music.ui.options import SponsorBlockSettingsView
from nameless.db import PlayerSettingsRepository, db

if TYPE_CHECKING:
    from nameless.nameless import Nameless

__all__ = ["MusicSettingsMixin"]


class MusicSettingsMixin(MusicCogBase):
    """Session toggles, guild defaults, and SponsorBlock configuration under ``/music settings``."""

    async def _load_or_update_guild_defaults(
        self,
        guild_id: int,
        *,
        volume: int | None = None,
        eq_preset: str | None = None,
        auto_pause: bool | None = None,
        auto_disconnect: bool | None = None,
        autoplay: bool | None = None,
    ) -> tuple[int, str | None, bool, bool, bool, str, bool]:
        has_updates = any(val is not None for val in (volume, eq_preset, auto_pause, auto_disconnect, autoplay))

        try:
            if not has_updates:
                async with db.get_session_context(commit=False) as session:
                    repo = PlayerSettingsRepository(session)
                    persisted = await repo.get_by_guild_id(guild_id)
                if persisted is None:
                    return 100, None, self.bot.config.music.auto_pause, True, True, DEFAULT_SPONSORBLOCK_MODE, False
                return (
                    persisted.default_volume,
                    persisted.default_eq_preset,
                    persisted.auto_pause,
                    persisted.auto_disconnect,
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
                if auto_disconnect is not None:
                    settings = await repo.set_auto_disconnect(guild_id, auto_disconnect)
                if autoplay is not None:
                    settings = await repo.set_autoplay(guild_id, autoplay)

                return (
                    settings.default_volume,
                    settings.default_eq_preset,
                    settings.auto_pause,
                    settings.auto_disconnect,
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
        auto_disconnect="Automatically disconnect when voice and WebRadio listeners are empty",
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
        auto_disconnect: bool | None = None,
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
            default_auto_disconnect,
            default_autoplay,
            default_sponsorblock_mode,
            updated,
        ) = await self._load_or_update_guild_defaults(
            ctx.guild.id,
            volume=volume,
            eq_preset=eq_preset,
            auto_pause=auto_pause,
            auto_disconnect=auto_disconnect,
            autoplay=autoplay,
        )
        embed = create_guild_defaults_embed(
            default_volume=default_volume,
            default_eq_preset=default_eq_preset,
            auto_pause=default_auto_pause,
            auto_disconnect=default_auto_disconnect,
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
