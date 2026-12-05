from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast, overload

import discord
import pomice
from discord.ext import commands

from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    resolve_sponsorblock_categories,
)
from nameless.db import PlayerSettingsRepository, db

from .exceptions import ConnectionFailedError, NotInVoiceError
from .player import CustomPlayer

if TYPE_CHECKING:
    from nameless.nameless import Nameless


@dataclass
class PlayerSnapshot:
    # playback state
    current_track: pomice.Track | None
    current_position: float
    queue_tracks: list[pomice.Track]
    auto_queue_items: list[pomice.Track | str]
    history_tracks: list[pomice.Track]

    # settings
    volume: int
    is_paused: bool
    loop_mode: pomice.LoopMode | None

    # custom state
    autoplay_enabled: bool
    auto_disconnect_enabled: bool
    auto_disconnect_timeout: int
    np_message_allowed: bool
    trigger_channel_id: int | None

    # filters
    speed: float
    pitch: float
    rate: float
    eq_bands: dict[int, float]

    # voice
    guild_id: int
    channel_id: int
    voice_session_id: str | None = None
    voice_token: str | None = None
    voice_endpoint: str | None = None

    # metadata
    is_current_track_autoplay: bool = False
    previous_track: pomice.Track | None = None
    sponsorblock_mode: str = DEFAULT_SPONSORBLOCK_MODE
    sponsorblock_categories: tuple[str, ...] = ()

    @classmethod
    async def capture(cls, player: CustomPlayer) -> PlayerSnapshot:
        voice_state = player.guild.me.voice if player.guild.me else None

        trigger_channel_id: int | None = None
        if player.trigger_channel:
            cid = getattr(player.trigger_channel, "id", None)
            if isinstance(cid, int):
                trigger_channel_id = cid
            elif hasattr(player.trigger_channel, "_get_channel"):
                channel = await player.trigger_channel._get_channel()
                cid_fetched = getattr(channel, "id", None)
                if isinstance(cid_fetched, int):
                    trigger_channel_id = cid_fetched

        return cls(
            # playback state
            current_track=player.current,
            current_position=float(player.position),
            queue_tracks=list(player.queue._queue),
            auto_queue_items=list(player.auto_queue),
            history_tracks=list(player.history),
            # settings
            volume=player.volume,
            is_paused=player.is_paused,
            loop_mode=player.queue.loop_mode,
            # custom state
            autoplay_enabled=player.is_autoplay_enabled,
            auto_disconnect_enabled=player.is_auto_disconnect_enabled,
            auto_disconnect_timeout=player._auto_disconnect_timeout,
            np_message_allowed=player.np_message_allowed,
            trigger_channel_id=trigger_channel_id,
            # filters
            speed=player.speed,
            pitch=player.pitch,
            rate=player.rate,
            eq_bands=player.eq_bands.copy(),
            # voice
            guild_id=player.guild.id,
            channel_id=player.channel.id if player.channel else 0,
            voice_session_id=voice_state.session_id if voice_state else None,
            # metadata
            is_current_track_autoplay=player.is_current_track_autoplay,
            previous_track=player._previous,
            sponsorblock_mode=player.sponsorblock_mode,
            sponsorblock_categories=player.sponsorblock_categories,
        )

    async def restore(self, player: CustomPlayer) -> None:
        await player.set_volume(self.volume)
        if self.loop_mode:
            player.queue.set_loop_mode(self.loop_mode)

        player._autoplay_enabled = self.autoplay_enabled
        player.set_auto_disconnect(self.auto_disconnect_enabled, self.auto_disconnect_timeout)
        player.np_message_allowed = self.np_message_allowed
        player._is_current_track_autoplay = self.is_current_track_autoplay
        player._previous = self.previous_track

        try:
            await player.set_sponsorblock_categories(
                self.sponsorblock_categories,
                mode=self.sponsorblock_mode,
            )
        except (ValueError, pomice.NodeRestException) as exc:
            logging.warning("Failed to restore SponsorBlock settings for guild %s: %s", self.guild_id, exc)

        # restore filters
        if self.speed != 1.0 or self.pitch != 1.0 or self.rate != 1.0:
            player.speed = self.speed
            player.pitch = self.pitch
            player._rate = self.rate
            await player._update_timescale_filter()

        if self.eq_bands:
            player.eq_bands = self.eq_bands.copy()
            await player._update_equalizer()

        # restore queues
        player.queue.clear()
        for track in self.queue_tracks:
            player.queue.put(track)

        player._auto_queue.clear()
        player._auto_queue.extend(self.auto_queue_items)

        player._history.clear()
        player._history.extend(self.history_tracks)

        # restore trigger channel if possible
        if self.trigger_channel_id and hasattr(player, "bot") and player.bot:
            channel = player.bot.get_channel(self.trigger_channel_id)
            if channel and isinstance(channel, discord.abc.Messageable):
                player.trigger_channel = channel

        # restore playback if track was active
        if self.current_track:
            await player.play(self.current_track, start=int(self.current_position))
            if self.is_paused:
                await player.set_pause(True)


class PlayerManager:
    if TYPE_CHECKING:
        bot: Nameless

    def __init__(self, bot: Nameless):
        self.bot = bot
        self._snapshots: dict[int, PlayerSnapshot] = {}

    async def create_snapshot(self, player: CustomPlayer) -> PlayerSnapshot:
        snapshot = await PlayerSnapshot.capture(player)
        self._snapshots[player.guild.id] = snapshot
        return snapshot

    def get_snapshot(self, guild_id: int) -> PlayerSnapshot | None:
        return self._snapshots.get(guild_id)

    async def restore_snapshot(self, player: CustomPlayer) -> bool:
        snapshot = self._snapshots.get(player.guild.id)
        if not snapshot:
            return False
        await snapshot.restore(player)
        return True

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

        await player.destroy()
        if ctx.guild:
            logging.info(f"Disconnected from voice channel in {ctx.guild.name}")
        return True

    async def ensure_same_voice_channel(self, ctx: commands.Context[Nameless], player: CustomPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member):
            return False

        if not ctx.author.voice or not ctx.author.voice.channel:
            return False

        if not player.channel:
            return True

        return ctx.author.voice.channel.id == player.channel.id
