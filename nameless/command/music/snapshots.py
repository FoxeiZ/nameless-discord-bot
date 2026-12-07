"""Playback snapshot capture, serialization, and SQLite persistence helpers."""

from __future__ import annotations

import contextlib
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import discord
import pomice

from nameless.command.music.player import CustomPlayer
from nameless.command.music.player.sponsorblock import DEFAULT_SPONSORBLOCK_MODE
from nameless.db import PlayerSnapshotRepository, db

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping
    from datetime import datetime

    from nameless.nameless import Nameless

__all__ = [
    "PlayerSnapshot",
    "delete_persisted_snapshot",
    "flush_active_snapshots",
    "persist_player_snapshot",
    "restore_persisted_snapshots",
]


def _capture_dsp_filters(player: CustomPlayer) -> dict[str, dict[str, float]]:
    """Extract non-EQ/timescale Pomice DSP filter settings from ``player``."""
    captured: dict[str, dict[str, float]] = {}
    filter_container = getattr(player, "filters", None)
    get_filters = getattr(filter_container, "get_filters", None)
    if not callable(get_filters):
        return captured

    raw_filters = get_filters()
    if not isinstance(raw_filters, list):
        return captured

    for active_filter in cast("list[object]", raw_filters):
        if isinstance(active_filter, pomice.Rotation):
            captured["rotation"] = {"hertz": float(active_filter.rotation_hertz)}
        elif isinstance(active_filter, pomice.Karaoke):
            captured["karaoke"] = {
                "level": float(active_filter.level),
                "mono_level": float(active_filter.mono_level),
                "filter_band": float(active_filter.filter_band),
                "filter_width": float(active_filter.filter_width),
            }
        elif isinstance(active_filter, pomice.LowPass):
            captured["lowpass"] = {"smoothing": float(active_filter.smoothing)}
        elif isinstance(active_filter, pomice.Tremolo):
            captured["tremolo"] = {
                "frequency": float(active_filter.frequency),
                "depth": float(active_filter.depth),
            }
        elif isinstance(active_filter, pomice.Vibrato):
            captured["vibrato"] = {
                "frequency": float(active_filter.frequency),
                "depth": float(active_filter.depth),
            }
        elif isinstance(active_filter, pomice.Distortion):
            captured["distortion"] = {
                "scale": float(active_filter.scale),
                "sin_offset": float(active_filter.sin_offset),
                "sin_scale": float(active_filter.sin_scale),
                "cos_offset": float(active_filter.cos_offset),
                "cos_scale": float(active_filter.cos_scale),
                "tan_offset": float(active_filter.tan_offset),
                "tan_scale": float(active_filter.tan_scale),
                "offset": float(active_filter.offset),
            }
        elif isinstance(active_filter, pomice.ChannelMix):
            captured["channelmix"] = {
                "left_to_left": float(active_filter.left_to_left),
                "right_to_right": float(active_filter.right_to_right),
                "left_to_right": float(active_filter.left_to_right),
                "right_to_left": float(active_filter.right_to_left),
            }

    return captured


async def _restore_dsp_filters(
    player: CustomPlayer,
    dsp_filters: Mapping[str, Mapping[str, float]],
) -> None:
    """Reapply captured DSP filters onto ``player``."""
    if not dsp_filters:
        return

    if (rot := dsp_filters.get("rotation")) is not None:
        await player.set_rotation(hertz=float(rot.get("hertz", 0.2)))
    if (karaoke := dsp_filters.get("karaoke")) is not None:
        await player.set_karaoke(
            level=float(karaoke.get("level", 1.0)),
            mono_level=float(karaoke.get("mono_level", 1.0)),
            filter_band=float(karaoke.get("filter_band", 220.0)),
            filter_width=float(karaoke.get("filter_width", 100.0)),
        )
    if (lowpass := dsp_filters.get("lowpass")) is not None:
        await player.set_lowpass(smoothing=float(lowpass.get("smoothing", 20.0)))
    if (tremolo := dsp_filters.get("tremolo")) is not None:
        await player.set_tremolo(
            frequency=float(tremolo.get("frequency", 2.0)),
            depth=float(tremolo.get("depth", 0.5)),
        )
    if (vibrato := dsp_filters.get("vibrato")) is not None:
        await player.set_vibrato(
            frequency=float(vibrato.get("frequency", 2.0)),
            depth=float(vibrato.get("depth", 0.5)),
        )
    if (distortion := dsp_filters.get("distortion")) is not None:
        await player.set_distortion(
            scale=float(distortion.get("scale", 1.0)),
            sin_offset=float(distortion.get("sin_offset", 0.0)),
            sin_scale=float(distortion.get("sin_scale", 1.0)),
            cos_offset=float(distortion.get("cos_offset", 0.0)),
            cos_scale=float(distortion.get("cos_scale", 1.0)),
            tan_offset=float(distortion.get("tan_offset", 0.0)),
            tan_scale=float(distortion.get("tan_scale", 1.0)),
            offset=float(distortion.get("offset", 0.0)),
        )
    if (channelmix := dsp_filters.get("channelmix")) is not None:
        await player.set_channel_mix(
            left_to_left=float(channelmix.get("left_to_left", 1.0)),
            right_to_right=float(channelmix.get("right_to_right", 1.0)),
            left_to_right=float(channelmix.get("left_to_right", 0.0)),
            right_to_left=float(channelmix.get("right_to_left", 0.0)),
        )


def _extract_requester_id(requester: object) -> int | None:
    if requester is None or getattr(requester, "bot", False) is True:
        return None
    raw_id = getattr(requester, "id", None)
    return raw_id if isinstance(raw_id, int) else None


def _resolve_requester(
    requester_id: int | None,
    *,
    bot: Nameless | None,
    guild: discord.Guild | None,
) -> discord.Member | discord.User | None:
    if requester_id is None:
        return None
    if guild is not None and (member := guild.get_member(requester_id)) is not None:
        return member
    if bot is not None:
        return bot.get_user(requester_id)
    return None


def _serialize_track(track: pomice.Track, *, include_original: bool = True) -> dict[str, Any]:
    """Convert a ``pomice.Track`` to a JSON-serializable dict."""
    track_type = getattr(track, "track_type", pomice.TrackType.OTHER)
    search_type = getattr(track, "_search_type", pomice.SearchType.ytsearch)
    raw_info = getattr(track, "info", None)
    info = dict(cast("dict[str, Any]", raw_info)) if isinstance(raw_info, dict) else {}
    info.setdefault("title", getattr(track, "title", "Unknown Title"))
    info.setdefault("author", getattr(track, "author", "Unknown Author"))
    info.setdefault("uri", getattr(track, "uri", ""))
    info.setdefault("identifier", getattr(track, "identifier", ""))
    info.setdefault("length", int(getattr(track, "length", 0) or 0))
    info.setdefault("isStream", bool(getattr(track, "is_stream", False)))
    info.setdefault("isSeekable", bool(getattr(track, "is_seekable", False)))

    payload: dict[str, Any] = {
        "track_id": str(track.track_id),
        "info": info,
        "track_type": str(getattr(track_type, "value", track_type)),
        "search_type": str(getattr(search_type, "value", search_type)),
        "timestamp": track.timestamp if isinstance(track.timestamp, (int, float)) else None,
        "requester_id": _extract_requester_id(getattr(track, "requester", None)),
    }
    original = getattr(track, "original", None)
    if include_original and isinstance(original, pomice.Track) and original is not track:
        payload["original"] = _serialize_track(original, include_original=False)
    return payload


def _deserialize_track(
    raw: object,
    *,
    bot: Nameless | None = None,
    guild: discord.Guild | None = None,
    allow_original: bool = True,
) -> pomice.Track | None:
    """Reconstruct a ``pomice.Track`` from a serialized dict."""
    if not isinstance(raw, dict):
        return None
    data = cast("dict[str, Any]", raw)
    track_id = data.get("track_id")
    raw_info = data.get("info")
    if not isinstance(track_id, str) or not isinstance(raw_info, dict):
        return None

    requester_id = data.get("requester_id")
    requester = _resolve_requester(requester_id if isinstance(requester_id, int) else None, bot=bot, guild=guild)
    timestamp = data.get("timestamp")
    track = pomice.Track(
        track_id=track_id,
        info=dict(cast("dict[str, Any]", raw_info)),
        track_type=pomice.TrackType(data.get("track_type", "other")),
        search_type=pomice.SearchType(data.get("search_type", "ytsearch")),
        timestamp=float(timestamp) if isinstance(timestamp, (int, float)) else None,
        requester=requester,
    )
    if allow_original and (raw_original := data.get("original")) is not None:
        restored_original = _deserialize_track(raw_original, bot=bot, guild=guild, allow_original=False)
        if restored_original is not None:
            track.original = restored_original
    return track


def _empty_dsp_filters() -> dict[str, dict[str, float]]:
    return {}


@dataclass
class PlayerSnapshot:
    """Serializable point-in-time snapshot of a guild's music player."""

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
    dsp_filters: dict[str, dict[str, float]] = field(default_factory=_empty_dsp_filters)

    def to_json(self) -> str:
        """Serialize this snapshot to JSON for persistent storage."""
        auto_queue_payload: list[dict[str, Any]] = []
        for item in self.auto_queue_items:
            if isinstance(item, str):
                auto_queue_payload.append({"kind": "str", "value": item})
            elif isinstance(item, pomice.Track):
                auto_queue_payload.append({"kind": "track", "value": _serialize_track(item)})

        payload: dict[str, Any] = {
            "current_track": _serialize_track(self.current_track) if self.current_track is not None else None,
            "current_position": self.current_position,
            "queue_tracks": [_serialize_track(t) for t in self.queue_tracks],
            "auto_queue_items": auto_queue_payload,
            "history_tracks": [_serialize_track(t) for t in self.history_tracks],
            "volume": self.volume,
            "is_paused": self.is_paused,
            "loop_mode": self.loop_mode.name if self.loop_mode is not None else None,
            "autoplay_enabled": self.autoplay_enabled,
            "auto_disconnect_enabled": self.auto_disconnect_enabled,
            "auto_disconnect_timeout": self.auto_disconnect_timeout,
            "np_message_allowed": self.np_message_allowed,
            "trigger_channel_id": self.trigger_channel_id,
            "speed": self.speed,
            "pitch": self.pitch,
            "rate": self.rate,
            "eq_bands": {str(band): gain for band, gain in self.eq_bands.items()},
            "dsp_filters": self.dsp_filters,
            "guild_id": self.guild_id,
            "channel_id": self.channel_id,
            "is_current_track_autoplay": self.is_current_track_autoplay,
            "previous_track": _serialize_track(self.previous_track) if self.previous_track is not None else None,
            "sponsorblock_mode": self.sponsorblock_mode,
            "sponsorblock_categories": list(self.sponsorblock_categories),
        }
        return json.dumps(payload)

    @classmethod
    def from_json(
        cls,
        raw: str,
        *,
        bot: Nameless | None = None,
        guild: discord.Guild | None = None,
    ) -> PlayerSnapshot:
        """Deserialize a ``PlayerSnapshot`` from JSON."""
        data = cast("dict[str, Any]", json.loads(raw))
        raw_loop = data.get("loop_mode")
        loop_mode: pomice.LoopMode | None = None
        if isinstance(raw_loop, str) and raw_loop in pomice.LoopMode.__members__:
            loop_mode = pomice.LoopMode[raw_loop]

        auto_queue_items: list[pomice.Track | str] = []
        raw_auto_queue = data.get("auto_queue_items")
        if isinstance(raw_auto_queue, list):
            for entry in cast("list[object]", raw_auto_queue):
                if not isinstance(entry, dict):
                    continue
                entry_dict = cast("dict[str, Any]", entry)
                kind = entry_dict.get("kind")
                val = entry_dict.get("value")
                if kind == "str" and isinstance(val, str):
                    auto_queue_items.append(val)
                elif kind == "track":
                    track_obj = _deserialize_track(val, bot=bot, guild=guild)
                    if track_obj is not None:
                        auto_queue_items.append(track_obj)

        raw_eq = data.get("eq_bands")
        eq_bands: dict[int, float] = {}
        if isinstance(raw_eq, dict):
            for key, gain in cast("dict[object, object]", raw_eq).items():
                if isinstance(gain, (int, float)):
                    with contextlib.suppress(TypeError, ValueError):
                        eq_bands[int(str(key))] = float(gain)

        raw_dsp = data.get("dsp_filters")
        dsp_filters: dict[str, dict[str, float]] = {}
        if isinstance(raw_dsp, dict):
            for name, params in cast("dict[object, object]", raw_dsp).items():
                if isinstance(name, str) and isinstance(params, dict):
                    dsp_filters[name] = {
                        str(k): float(v)
                        for k, v in cast("dict[object, object]", params).items()
                        if isinstance(v, (int, float))
                    }

        raw_categories = data.get("sponsorblock_categories")
        categories = (
            tuple(str(item) for item in cast("list[object]", raw_categories) if isinstance(item, str))
            if isinstance(raw_categories, list)
            else ()
        )

        queue_tracks = [
            track
            for raw_track in cast("list[object]", data.get("queue_tracks") or [])
            if (track := _deserialize_track(raw_track, bot=bot, guild=guild)) is not None
        ]
        history_tracks = [
            track
            for raw_track in cast("list[object]", data.get("history_tracks") or [])
            if (track := _deserialize_track(raw_track, bot=bot, guild=guild)) is not None
        ]

        return cls(
            current_track=_deserialize_track(data.get("current_track"), bot=bot, guild=guild),
            current_position=float(data.get("current_position", 0.0) or 0.0),
            queue_tracks=queue_tracks,
            auto_queue_items=auto_queue_items,
            history_tracks=history_tracks,
            volume=int(data.get("volume", 100)),
            is_paused=bool(data.get("is_paused", False)),
            loop_mode=loop_mode,
            autoplay_enabled=bool(data.get("autoplay_enabled", True)),
            auto_disconnect_enabled=bool(data.get("auto_disconnect_enabled", True)),
            auto_disconnect_timeout=int(data.get("auto_disconnect_timeout", 300)),
            np_message_allowed=bool(data.get("np_message_allowed", True)),
            trigger_channel_id=(raw_tc if isinstance(raw_tc := data.get("trigger_channel_id"), int) else None),
            speed=float(data.get("speed", 1.0)),
            pitch=float(data.get("pitch", 1.0)),
            rate=float(data.get("rate", 1.0)),
            eq_bands=eq_bands,
            dsp_filters=dsp_filters,
            guild_id=int(data["guild_id"]),
            channel_id=int(data["channel_id"]),
            is_current_track_autoplay=bool(data.get("is_current_track_autoplay", False)),
            previous_track=_deserialize_track(data.get("previous_track"), bot=bot, guild=guild),
            sponsorblock_mode=str(data.get("sponsorblock_mode", DEFAULT_SPONSORBLOCK_MODE)),
            sponsorblock_categories=categories,
        )

    @classmethod
    async def capture(cls, player: CustomPlayer) -> PlayerSnapshot:
        """Capture the runtime state of ``player`` into a snapshot."""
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
            dsp_filters=_capture_dsp_filters(player),
        )

    async def restore(self, player: CustomPlayer) -> None:
        """Apply this snapshot onto ``player``."""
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

        await _restore_dsp_filters(player, self.dsp_filters)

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
            is_stream = getattr(self.current_track, "is_stream", False) is True
            is_seekable = getattr(self.current_track, "is_seekable", True) is not False
            start_pos = 0 if (is_stream or not is_seekable) else max(0, int(self.current_position))
            await player.play(self.current_track, start=start_pos)
            if self.is_paused:
                await player.set_pause(True)
        elif not player.queue.is_empty:
            await player.do_next()


def _has_active_playback(player: CustomPlayer) -> bool:
    return player.current is not None or not player.queue.is_empty


async def delete_persisted_snapshot(
    guild_id: int,
    memory_snapshots: dict[int, PlayerSnapshot] | None = None,
) -> bool:
    """Remove any persisted snapshot row for ``guild_id``."""
    if memory_snapshots is not None:
        memory_snapshots.pop(guild_id, None)
    try:
        async with db.get_session_context() as session:
            repo = PlayerSnapshotRepository(session)
            return await repo.delete_by_guild_id(guild_id)
    except RuntimeError as exc:
        if "not initialized" in str(exc).lower():
            return False
        raise


async def persist_player_snapshot(
    player: CustomPlayer,
    memory_snapshots: dict[int, PlayerSnapshot] | None = None,
) -> bool:
    """Persist ``player`` state to SQLite when active, or delete any stale snapshot when idle."""
    guild = getattr(player, "guild", None)
    if guild is None:
        return False

    if not _has_active_playback(player) or getattr(player, "channel", None) is None:
        await delete_persisted_snapshot(guild.id, memory_snapshots)
        return False

    snapshot = await PlayerSnapshot.capture(player)
    if memory_snapshots is not None:
        memory_snapshots[guild.id] = snapshot

    payload_json = snapshot.to_json()
    try:
        async with db.get_session_context() as session:
            repo = PlayerSnapshotRepository(session)
            await repo.upsert_snapshot(
                guild_id=snapshot.guild_id,
                channel_id=snapshot.channel_id,
                trigger_channel_id=snapshot.trigger_channel_id,
                payload_json=payload_json,
            )
        return True
    except RuntimeError as exc:
        if "not initialized" in str(exc).lower():
            logging.debug("Database not initialized; skipping snapshot persistence for guild %s", guild.id)
            return False
        raise


async def flush_active_snapshots(
    players: Iterable[CustomPlayer],
    memory_snapshots: dict[int, PlayerSnapshot] | None = None,
) -> int:
    """Persist snapshots for every active player in ``players``."""
    saved = 0
    for player in players:
        try:
            if await persist_player_snapshot(player, memory_snapshots):
                saved += 1
        except Exception:
            guild_id = player.guild.id if getattr(player, "guild", None) else "Unknown"
            logging.exception("Failed to flush playback snapshot for guild %s", guild_id)
    return saved


async def restore_persisted_snapshots(
    bot: Nameless,
    *,
    apply_defaults: Callable[[CustomPlayer], None],
    apply_guild_settings: Callable[[CustomPlayer], Awaitable[None]],
    memory_snapshots: dict[int, PlayerSnapshot] | None = None,
    now: datetime | None = None,
) -> int:
    """Reconnect and restore fresh persisted guild playback snapshots on startup."""
    max_age_seconds = getattr(bot.config.music, "snapshot_restore_ttl", 1800)
    try:
        async with db.get_session_context() as session:
            repo = PlayerSnapshotRepository(session)
            await repo.delete_stale(max_age_seconds=max_age_seconds, now=now)
            if max_age_seconds <= 0:
                return 0
            rows = await repo.list_recent(max_age_seconds=max_age_seconds, now=now)
    except RuntimeError as exc:
        if "not initialized" in str(exc).lower():
            logging.debug("Database not initialized; skipping startup snapshot restoration")
            return 0
        raise

    restored = 0
    for row in rows:
        guild = bot.get_guild(row.guild_id)
        if guild is None:
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)
            continue

        if guild.voice_client is not None:
            continue

        channel = guild.get_channel(row.channel_id)
        if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)
            continue

        if not any(not member.bot for member in channel.members):
            logging.info(
                "Skipping snapshot restore for guild %s (#%s): no human listeners remain",
                guild.id,
                channel.name,
            )
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)
            continue

        try:
            snapshot = PlayerSnapshot.from_json(row.payload_json, bot=bot, guild=guild)
        except (ValueError, KeyError, TypeError) as exc:
            logging.warning("Discarding corrupt playback snapshot for guild %s: %s", guild.id, exc)
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)
            continue

        if snapshot.current_track is None and not snapshot.queue_tracks:
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)
            continue

        player: CustomPlayer | None = None
        try:
            reconnected = await channel.connect(self_deaf=True, cls=CustomPlayer)
            voice_client = cast("object", getattr(guild, "voice_client", None))
            player = voice_client if isinstance(voice_client, CustomPlayer) else reconnected
            apply_defaults(player)
            await apply_guild_settings(player)
            await snapshot.restore(player)
            restored += 1
            logging.info(
                "Restored persisted playback session for guild %s in #%s",
                guild.id,
                channel.name,
            )
        except Exception as exc:
            logging.warning("Failed to restore playback snapshot for guild %s: %s", guild.id, exc, exc_info=True)
            if player is not None:
                with contextlib.suppress(Exception):
                    await player.destroy()
            await delete_persisted_snapshot(row.guild_id, memory_snapshots)

    return restored
