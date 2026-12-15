"""Runtime voice player lifecycle and guild defaults management."""

from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING, Literal, cast, overload

import discord
import pomice
from discord.ext import commands

from nameless.command.music.exceptions import ConnectionFailedError, NotInVoiceError
from nameless.command.music.player import CustomPlayer, PlayerUiHooks
from nameless.command.music.player.sponsorblock import resolve_sponsorblock_categories
from nameless.command.music.snapshots import (
    PlayerSnapshot,
    delete_persisted_snapshot,
    flush_active_snapshots,
    persist_player_snapshot,
    restore_persisted_snapshots,
)
from nameless.command.music.ui.embeds import create_info_embed, create_now_playing_embed
from nameless.command.music.ui.views import MusicControlView
from nameless.db import PlayerSettingsRepository, db

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from nameless.nameless import Nameless

__all__ = ["PlayerManager", "PlayerSnapshot"]


def _is_controller_view(view: discord.ui.View) -> bool:
    return isinstance(view, MusicControlView)


class PlayerManager:
    """Coordinates voice connection setup, guild settings loading, and snapshot recovery."""

    if TYPE_CHECKING:
        bot: Nameless

    def __init__(self, bot: Nameless) -> None:
        self.bot = bot
        self._snapshots: dict[int, PlayerSnapshot] = {}
        self._ui_hooks = PlayerUiHooks(
            build_controller_view=MusicControlView,
            is_controller_view=_is_controller_view,
            build_now_playing_embed=create_now_playing_embed,
            build_info_embed=create_info_embed,
            on_inactivity_disconnect=self._handle_inactivity_disconnect,
        )

    async def _handle_inactivity_disconnect(self, guild_id: int) -> bool:
        removed = await self.delete_persisted_snapshot(guild_id)
        try:
            cog = self.bot.get_cog("webradio")
        except AttributeError:
            cog = None
        disconnect_fn = getattr(cog, "handle_player_disconnected", None)
        if callable(disconnect_fn):
            try:
                result = disconnect_fn(guild_id)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logging.warning(
                    "Failed to cleanup WebRadio after inactivity disconnect for guild %s: %s",
                    guild_id,
                    exc,
                )
        return removed

    async def create_snapshot(self, player: CustomPlayer) -> PlayerSnapshot:
        """Capture and cache an in-memory snapshot for ``player``."""
        snapshot = await PlayerSnapshot.capture(player)
        self._snapshots[player.guild.id] = snapshot
        return snapshot

    def get_snapshot(self, guild_id: int) -> PlayerSnapshot | None:
        """Return the cached in-memory snapshot for ``guild_id``, if any."""
        return self._snapshots.get(guild_id)

    async def restore_snapshot(self, player: CustomPlayer) -> bool:
        """Restore the cached in-memory snapshot onto ``player``."""
        player.set_ui_hooks(self._ui_hooks)
        snapshot = self._snapshots.get(player.guild.id)
        if not snapshot:
            return False
        await snapshot.restore(player)
        return True

    async def reconnect_player(
        self,
        guild: discord.Guild,
        voice_channel: discord.VoiceChannel | discord.StageChannel,
        *,
        auto_pause_enabled: bool | None = None,
    ) -> CustomPlayer:
        """Reconnect to ``voice_channel``, restore hooks/snapshot state, and preserve auto-pause."""
        reconnected = await voice_channel.connect(self_deaf=True, cls=CustomPlayer)
        reconnected_player = cast("CustomPlayer", guild.voice_client or reconnected)
        reconnected_player.set_ui_hooks(self._ui_hooks)
        if not await self.restore_snapshot(reconnected_player):
            self._apply_player_defaults(reconnected_player)
        if auto_pause_enabled is not None:
            reconnected_player.set_auto_pause(auto_pause_enabled)
        return reconnected_player

    async def delete_persisted_snapshot(self, guild_id: int) -> bool:
        """Remove any persisted snapshot row for ``guild_id``."""
        return await delete_persisted_snapshot(guild_id, self._snapshots)

    async def persist_player_snapshot(self, player: CustomPlayer) -> bool:
        """Persist ``player`` state to SQLite when active, or delete any stale snapshot when idle."""
        return await persist_player_snapshot(player, self._snapshots)

    async def flush_active_snapshots(self, players: Iterable[CustomPlayer]) -> int:
        """Persist snapshots for every active player in ``players``."""
        return await flush_active_snapshots(players, self._snapshots)

    async def restore_persisted_snapshots(self, *, now: datetime | None = None) -> int:
        """Reconnect and restore fresh persisted guild playback snapshots on startup."""
        return await restore_persisted_snapshots(
            self.bot,
            apply_defaults=self._apply_player_defaults,
            apply_guild_settings=self._apply_guild_settings,
            memory_snapshots=self._snapshots,
            now=now,
        )

    async def validate_voice_permissions(
        self,
        ctx: commands.Context[Nameless],
        *,
        bypass_checks: bool = False,
    ) -> None:
        if not isinstance(ctx.author, discord.Member):
            raise commands.CommandError("This command can only be used in a server!")

        if bypass_checks:
            return

        if not ctx.author.voice or not ctx.author.voice.channel:
            raise NotInVoiceError()

    @overload
    async def get_player(
        self,
        ctx: commands.Context[Nameless],
        *,
        connect_if_needed: bool = False,
        raise_on_unconnected: Literal[True],
    ) -> CustomPlayer: ...

    @overload
    async def get_player(
        self,
        ctx: commands.Context[Nameless],
        *,
        connect_if_needed: Literal[True],
        raise_on_unconnected: Literal[True],
    ) -> CustomPlayer: ...

    @overload
    async def get_player(
        self,
        ctx: commands.Context[Nameless],
        *,
        connect_if_needed: Literal[True],
        raise_on_unconnected: Literal[False] = False,
    ) -> CustomPlayer | None: ...

    @overload
    async def get_player(
        self,
        ctx: commands.Context[Nameless],
        *,
        connect_if_needed: Literal[False] = False,
        raise_on_unconnected: Literal[False] = False,
    ) -> CustomPlayer | None: ...

    async def get_player(
        self,
        ctx: commands.Context[Nameless],
        *,
        connect_if_needed: bool = False,
        raise_on_unconnected: bool = False,
    ) -> CustomPlayer | None:
        if not ctx.guild:
            raise commands.CommandError("This command can only be used in a server!")

        if ctx.guild.voice_client:
            if not isinstance(ctx.guild.voice_client, self._get_custom_player_class()):
                raise ValueError("Voice client is not a CustomPlayer instance!")
            return ctx.guild.voice_client

        if raise_on_unconnected:
            raise ConnectionFailedError("No active voice connection found.")

        if connect_if_needed:
            return await self.connect_to_voice(ctx)

        return None

    async def get_player_by_guild_id(self, guild_id: int) -> CustomPlayer | None:
        guild = self.bot.get_guild(guild_id)
        if not guild or not guild.voice_client:
            return None

        if not isinstance(guild.voice_client, self._get_custom_player_class()):
            raise ValueError("Voice client is not a CustomPlayer instance!")

        return guild.voice_client

    async def get_or_create_player(self, ctx: commands.Context[Nameless]) -> CustomPlayer:
        player = await self.get_player(ctx, connect_if_needed=True, raise_on_unconnected=False)
        if player is None:
            raise ConnectionFailedError("Could not establish voice connection")
        return player

    async def connect_to_voice(
        self,
        ctx: commands.Context[Nameless],
        channel: discord.VoiceChannel | discord.StageChannel | None = None,
        bypass_checks: bool = False,
    ) -> CustomPlayer | None:
        await self.validate_voice_permissions(ctx, bypass_checks=bypass_checks)

        if channel is None and isinstance(ctx.author, discord.Member):
            if ctx.author.voice and ctx.author.voice.channel:
                channel = ctx.author.voice.channel
            else:
                raise NotInVoiceError()

        if not channel:
            raise NotInVoiceError()

        try:
            await channel.connect(self_deaf=True, cls=CustomPlayer)
            assert ctx.guild is not None  # for type checking
            player = cast("CustomPlayer", ctx.guild.voice_client)
            player.trigger_channel = ctx.channel
            self._apply_player_defaults(player)
            await self._apply_guild_settings(player)
            player.start_disconnect_timer()

            if ctx.guild:
                logging.info(f"Connected to voice channel: {channel.name} in {ctx.guild.name}")
            return player

        except discord.ClientException as e:
            if "already connected" in str(e).lower():
                assert ctx.guild is not None  # for type checking
                return cast("CustomPlayer", ctx.guild.voice_client)
            raise ConnectionFailedError(str(e)) from e
        except Exception as e:
            logging.error(f"Failed to connect to voice channel: {e}")
            raise ConnectionFailedError(str(e)) from e

    def _apply_player_defaults(self, player: CustomPlayer) -> None:
        """Apply the configured auto-pause and auto-disconnect behaviour to a new player."""
        music_config = self.bot.config.music
        player.set_ui_hooks(self._ui_hooks)
        player.set_auto_pause(music_config.auto_pause)
        player.set_auto_disconnect(True, music_config.auto_disconnect_timeout)

    async def _apply_guild_settings(self, player: CustomPlayer) -> None:
        """Load persisted guild player settings and apply them to a new player."""
        try:
            async with db.get_session_context(commit=False) as session:
                repo = PlayerSettingsRepository(session)
                settings = await repo.get_by_guild_id(player.guild.id)
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                logging.debug("Database not initialized; using config defaults for guild %s", player.guild.id)
                return
            raise

        if settings is None:
            return

        player.set_auto_pause(settings.auto_pause)
        player.set_auto_disconnect(settings.auto_disconnect, self.bot.config.music.auto_disconnect_timeout)
        player.set_autoplay(settings.autoplay)

        current_volume = player.volume if hasattr(player, "_volume") else 100
        if settings.default_volume != current_volume:
            await player.set_volume(settings.default_volume)

        if settings.default_eq_preset:
            try:
                await player.apply_preset(settings.default_eq_preset)
            except ValueError:
                logging.warning(
                    "Ignoring unknown persisted EQ preset %r for guild %s",
                    settings.default_eq_preset,
                    player.guild.id,
                )

        try:
            sb_categories = resolve_sponsorblock_categories(
                settings.sponsorblock_mode,
                settings.sponsorblock_categories,
            )
            await player.set_sponsorblock_categories(sb_categories, mode=settings.sponsorblock_mode)
        except (ValueError, pomice.NodeRestException) as exc:
            logging.warning(
                "Failed to apply persisted SponsorBlock settings (%r) for guild %s: %s",
                settings.sponsorblock_mode,
                player.guild.id,
                exc,
            )

    def _get_custom_player_class(self):
        return CustomPlayer

    async def disconnect_player(self, ctx: commands.Context[Nameless]) -> bool:
        player = await self.get_player(ctx, connect_if_needed=False)
        if not player:
            return False

        guild = ctx.guild or getattr(player, "guild", None)
        await player.destroy()
        if guild is not None:
            await self.delete_persisted_snapshot(guild.id)
            logging.info(f"Disconnected from voice channel in {guild.name}")
        return True

    async def ensure_same_voice_channel(self, ctx: commands.Context[Nameless], player: CustomPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member):
            return False

        if not ctx.author.voice or not ctx.author.voice.channel:
            return False

        if not player.channel:
            return True

        return ctx.author.voice.channel.id == player.channel.id
