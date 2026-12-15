from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.player.presets import PRESETS, FilterPreset
from nameless.command.music.player_manager import PlayerManager, PlayerSnapshot
from nameless.command.music.ui.views import MusicControlView
from nameless.config import NamelessConfig
from nameless.db import PlayerSettingsRepository, PlayerSnapshotRepository, db
from nameless.db.migrations import upgrade_to_head
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@dataclass
class MockPlayerHandle:
    player: CustomPlayer
    set_volume: AsyncMock
    apply_preset: AsyncMock


@pytest.fixture(scope="module")
def music_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("music_settings_db") / "music.db"


@pytest.fixture(scope="module", autouse=True)
async def setup_music_db(music_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{music_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _make_player_for_guild(guild_id: int) -> MockPlayerHandle:
    player = CustomPlayer.__new__(CustomPlayer)
    player.np_message_allowed = True
    player.trigger_channel = None
    player.queue = CustomQueue()
    player._autoplay_enabled = True
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player._auto_pause_enabled = True
    player._auto_paused_by_empty_vc = False
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._filters = pomice.Filters()
    player._inactive_disconnect_task = None
    player._is_connected = True
    player._current = None
    player._paused = False
    player._volume = 100
    player.speed = 1.0
    player.pitch = 1.0
    player._rate = 1.0
    player.eq_bands = {}
    player._guild = MagicMock(spec=discord.Guild, id=guild_id, name=f"Guild {guild_id}")
    player.channel = MagicMock(spec=discord.VoiceChannel, id=9001, name="music")
    player._logger = logging.getLogger(f"test_player_{guild_id}")

    async def fake_set_volume(volume: int) -> int:
        player._volume = volume
        return volume

    async def fake_apply_preset(preset_name: str) -> FilterPreset:
        if preset_name not in PRESETS:
            raise ValueError(f"Unknown preset: {preset_name}")
        preset = PRESETS[preset_name]
        if preset.eq_bands:
            player.eq_bands = dict(preset.eq_bands)
        return preset

    mock_set_volume = AsyncMock(side_effect=fake_set_volume)
    mock_apply_preset = AsyncMock(side_effect=fake_apply_preset)
    player.set_volume = mock_set_volume
    player.apply_preset = mock_apply_preset
    return MockPlayerHandle(player=player, set_volume=mock_set_volume, apply_preset=mock_apply_preset)


def _make_voice_ctx(guild_id: int, player: CustomPlayer) -> commands.Context[Nameless]:
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.name = f"Guild {guild_id}"
    guild.voice_client = None

    channel = MagicMock(spec=discord.VoiceChannel)
    channel.id = 9001
    channel.name = "music"

    async def fake_connect(*, self_deaf: bool = True, cls: Any = None) -> CustomPlayer:
        guild.voice_client = player
        return player

    channel.connect = AsyncMock(side_effect=fake_connect)

    voice_state = MagicMock()
    voice_state.channel = channel

    author = MagicMock(spec=discord.Member)
    author.voice = voice_state

    ctx = MagicMock(spec=commands.Context)
    ctx.guild = guild
    ctx.author = author
    ctx.channel = MagicMock(spec=discord.TextChannel)
    return cast("commands.Context[Nameless]", ctx)


@pytest.mark.asyncio
async def test_player_settings_repository_crud() -> None:
    guild_id = 424201
    async with db.get_session_context() as session:
        repo = PlayerSettingsRepository(session)
        assert await repo.get_by_guild_id(guild_id) is None

        created = await repo.get_or_create_settings(guild_id)
        assert created.GuildId == guild_id
        assert created.default_volume == 100
        assert created.default_eq_preset is None
        assert created.auto_pause is True
        assert created.auto_disconnect is True
        assert created.autoplay is True

        await repo.set_default_volume(guild_id, 75)
        await repo.set_default_eq_preset(guild_id, "bassboost")
        await repo.set_auto_pause(guild_id, False)
        await repo.set_auto_disconnect(guild_id, False)
        await repo.set_autoplay(guild_id, False)

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSettingsRepository(session)
        loaded = await repo.get_by_guild_id(guild_id)
        assert loaded is not None
        assert loaded.default_volume == 75
        assert loaded.default_eq_preset == "bassboost"
        assert loaded.auto_pause is False
        assert loaded.auto_disconnect is False
        assert loaded.autoplay is False

        with pytest.raises(ValueError, match="between 0 and 500"):
            await repo.set_default_volume(guild_id, 501)

    async with db.get_session_context() as session:
        repo = PlayerSettingsRepository(session)
        assert await repo.delete_by_guild_id(guild_id) is True
        assert await repo.delete_by_guild_id(guild_id) is False


@pytest.mark.asyncio
async def test_player_manager_loads_persisted_guild_settings() -> None:
    guild_id = 424202
    async with db.get_session_context() as session:
        repo = PlayerSettingsRepository(session)
        await repo.set_default_volume(guild_id, 65)
        await repo.set_default_eq_preset(guild_id, "bassboost")
        await repo.set_auto_pause(guild_id, False)
        await repo.set_autoplay(guild_id, False)

    bot = MagicMock()
    bot.config = NamelessConfig()
    manager = PlayerManager(bot)

    handle = _make_player_for_guild(guild_id)
    ctx = _make_voice_ctx(guild_id, handle.player)

    initialized = await manager.get_or_create_player(ctx)
    assert initialized is handle.player
    assert initialized.volume == 65
    assert initialized.is_auto_pause_enabled is False
    assert initialized.is_autoplay_enabled is False
    assert initialized.eq_bands == {0: 0.20, 1: 0.15, 2: 0.10, 3: 0.05}
    handle.set_volume.assert_awaited_once_with(65)
    handle.apply_preset.assert_awaited_once_with("bassboost")


@pytest.mark.asyncio
async def test_player_manager_ignores_unknown_persisted_preset_and_uses_defaults(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guild_without_row = 424203
    guild_with_bad_preset = 424204

    async with db.get_session_context() as session:
        repo = PlayerSettingsRepository(session)
        await repo.set_default_eq_preset(guild_with_bad_preset, "nonexistent-preset")

    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.config.music.auto_pause = False
    manager = PlayerManager(bot)

    default_handle = _make_player_for_guild(guild_without_row)
    default_ctx = _make_voice_ctx(guild_without_row, default_handle.player)
    await manager.get_or_create_player(default_ctx)
    assert default_handle.player.volume == 100
    assert default_handle.player.is_auto_pause_enabled is False
    assert default_handle.player.is_autoplay_enabled is True
    default_handle.set_volume.assert_not_awaited()

    bad_preset_handle = _make_player_for_guild(guild_with_bad_preset)
    bad_preset_ctx = _make_voice_ctx(guild_with_bad_preset, bad_preset_handle.player)
    with caplog.at_level(logging.WARNING):
        await manager.get_or_create_player(bad_preset_ctx)

    assert "Ignoring unknown persisted EQ preset" in caplog.text


def _make_real_track(
    track_id: str,
    title: str,
    *,
    author: str = "Artist",
    length: int = 210_000,
    is_stream: bool = False,
    is_seekable: bool = True,
    requester: discord.Member | None = None,
) -> pomice.Track:
    return pomice.Track(
        track_id=track_id,
        info={
            "title": title,
            "author": author,
            "uri": f"https://example.com/{track_id}",
            "identifier": track_id,
            "length": length,
            "isStream": is_stream,
            "isSeekable": is_seekable,
        },
        track_type=pomice.TrackType.YOUTUBE,
        search_type=pomice.SearchType.ytsearch,
        requester=requester,
    )


@pytest.mark.asyncio
async def test_player_snapshot_repository_crud_and_ttl() -> None:
    guild_fresh = 424301
    guild_stale = 424302
    base_time = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

    async with db.get_session_context() as session:
        repo = PlayerSnapshotRepository(session)
        await repo.upsert_snapshot(
            guild_id=guild_fresh,
            channel_id=101,
            trigger_channel_id=201,
            payload_json='{"v": 1}',
            updated_at=base_time - timedelta(seconds=60),
        )
        await repo.upsert_snapshot(
            guild_id=guild_fresh,
            channel_id=102,
            trigger_channel_id=202,
            payload_json='{"v": 2}',
            updated_at=base_time - timedelta(seconds=30),
        )
        await repo.upsert_snapshot(
            guild_id=guild_stale,
            channel_id=103,
            trigger_channel_id=None,
            payload_json='{"v": 99}',
            updated_at=base_time - timedelta(seconds=3600),
        )

        recent = await repo.list_recent(max_age_seconds=1800, now=base_time)
        assert [row.guild_id for row in recent] == [guild_fresh]
        assert recent[0].channel_id == 102
        assert recent[0].payload_json == '{"v": 2}'

        assert await repo.list_recent(max_age_seconds=0, now=base_time) == []
        deleted_stale = await repo.delete_stale(max_age_seconds=1800, now=base_time)
        assert deleted_stale >= 1
        assert await repo.get_by_guild_id(guild_stale) is None
        assert await repo.delete_by_guild_id(guild_fresh) is True
        assert await repo.delete_by_guild_id(guild_fresh) is False


@pytest.mark.asyncio
async def test_player_snapshot_json_roundtrip_with_dsp_filters_and_tracks() -> None:
    guild_id = 424303
    requester = MagicMock(spec=discord.Member, id=555001, bot=False)
    guild = MagicMock(spec=discord.Guild, id=guild_id, name="Snapshot Guild")
    guild.me = None
    guild.get_member = MagicMock(side_effect={555001: requester}.get)
    text_channel = MagicMock(spec=discord.TextChannel, id=777001)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=888001)

    bot = MagicMock()
    bot.get_channel = MagicMock(return_value=text_channel)
    bot.get_user = MagicMock(return_value=None)

    source_handle = _make_player_for_guild(guild_id)
    source = source_handle.player
    source._guild = guild
    source.channel = voice_channel
    source.trigger_channel = text_channel
    source._bot = bot
    source._volume = 65
    source._paused = True
    source._is_connected = True
    source._last_position = 45_000
    source._last_update = 0.0
    source._autoplay_enabled = False
    source._auto_disconnect_enabled = True
    source._auto_disconnect_timeout = 180
    source.np_message_allowed = True
    source._is_current_track_autoplay = False
    source._sponsorblock_mode = "strict"
    source._sponsorblock_categories = ("sponsor", "intro")
    source.speed = 1.15
    source.pitch = 1.05
    source._rate = 1.0
    source.eq_bands = {0: 0.25, 4: -0.1}
    source._filters = pomice.Filters()
    source._filters.add_filter(filter=pomice.Rotation(tag="rotation", rotation_hertz=0.25))
    source._filters.add_filter(filter=pomice.Karaoke(tag="karaoke", level=0.8, mono_level=0.5, filter_band=210.0))
    source._filters.add_filter(filter=pomice.LowPass(tag="lowpass", smoothing=18.0))
    source._filters.add_filter(filter=pomice.Tremolo(tag="tremolo", frequency=2.5, depth=0.4))
    source._filters.add_filter(filter=pomice.Vibrato(tag="vibrato", frequency=3.0, depth=0.3))
    source._filters.add_filter(filter=pomice.Distortion(tag="distortion", scale=1.2))
    source._filters.add_filter(
        filter=pomice.ChannelMix(tag="channelmix", left_to_left=0.8, right_to_right=0.8, left_to_right=0.2)
    )

    current = _make_real_track("enc-1", "Current Song", requester=requester)
    queued = _make_real_track("enc-2", "Queued Song", requester=requester)
    history = _make_real_track("enc-0", "Previous Song", requester=requester)
    source._current = current
    source._previous = history
    source.queue.put(queued)
    source.queue.set_loop_mode(pomice.LoopMode.QUEUE)
    source._auto_queue = deque(["https://example.com/next", _make_real_track("enc-auto", "Auto Track")])
    source._history = deque([history], maxlen=100)

    captured = await PlayerSnapshot.capture(source)
    restored = PlayerSnapshot.from_json(captured.to_json(), bot=bot, guild=guild)

    assert restored.current_track is not None
    assert restored.current_track.track_id == "enc-1"
    assert restored.current_track.requester is requester
    assert [t.track_id for t in restored.queue_tracks] == ["enc-2"]
    assert restored.loop_mode is pomice.LoopMode.QUEUE
    assert restored.eq_bands == {0: 0.25, 4: -0.1}
    assert set(restored.dsp_filters) == {
        "rotation",
        "karaoke",
        "lowpass",
        "tremolo",
        "vibrato",
        "distortion",
        "channelmix",
    }

    target_handle = _make_player_for_guild(guild_id)
    target = target_handle.player
    target._guild = guild
    target._bot = bot
    target._update_timescale_filter = AsyncMock()
    target._update_equalizer = AsyncMock()
    target.set_sponsorblock_categories = AsyncMock()
    target.set_rotation = AsyncMock()
    target.set_karaoke = AsyncMock()
    target.set_lowpass = AsyncMock()
    target.set_tremolo = AsyncMock()
    target.set_vibrato = AsyncMock()
    target.set_distortion = AsyncMock()
    target.set_channel_mix = AsyncMock()
    target.play = AsyncMock()
    target.set_pause = AsyncMock()
    target.set_auto_disconnect = MagicMock()

    await restored.restore(target)

    target_handle.set_volume.assert_awaited_once_with(65)
    target.set_sponsorblock_categories.assert_awaited_once_with(("sponsor", "intro"), mode="strict")
    target.set_rotation.assert_awaited_once_with(hertz=0.25)
    target.set_karaoke.assert_awaited_once_with(level=0.8, mono_level=0.5, filter_band=210.0, filter_width=100.0)
    target.set_lowpass.assert_awaited_once_with(smoothing=18.0)
    target.set_tremolo.assert_awaited_once_with(frequency=2.5, depth=0.4)
    target.set_vibrato.assert_awaited_once_with(frequency=3.0, depth=0.3)
    target.set_distortion.assert_awaited_once()
    target.set_channel_mix.assert_awaited_once_with(
        left_to_left=0.8, right_to_right=0.8, left_to_right=0.2, right_to_left=0.0
    )
    target.play.assert_awaited_once()
    assert target.play.await_args is not None
    assert target.play.await_args.kwargs["start"] == 45_000
    target.set_pause.assert_awaited_once_with(True)


@pytest.mark.asyncio
async def test_restore_persisted_snapshots_restores_human_vc_and_skips_empty_or_expired() -> None:
    now = datetime(2026, 12, 7, 13, 0, tzinfo=UTC)
    human_guild_id = 424304
    empty_guild_id = 424305
    expired_guild_id = 424306

    human_member = MagicMock(spec=discord.Member, id=901, bot=False)
    bot_member = MagicMock(spec=discord.Member, id=902, bot=True)

    restored_player = _make_player_for_guild(human_guild_id).player
    restored_player._update_timescale_filter = AsyncMock()
    restored_player._update_equalizer = AsyncMock()
    restored_player.set_sponsorblock_categories = AsyncMock()
    restored_player.play = AsyncMock()
    restored_player.set_pause = AsyncMock()
    restored_player.set_auto_disconnect = MagicMock()

    human_channel = MagicMock(spec=discord.VoiceChannel, id=6001, name="Music")
    human_channel.members = [bot_member, human_member]
    empty_channel = MagicMock(spec=discord.VoiceChannel, id=6002, name="Empty")
    empty_channel.members = [bot_member]

    human_guild = MagicMock(spec=discord.Guild, id=human_guild_id, name="Active Guild")
    human_guild.voice_client = None
    human_guild.get_channel = MagicMock(return_value=human_channel)
    human_guild.get_member = MagicMock(return_value=human_member)

    empty_guild = MagicMock(spec=discord.Guild, id=empty_guild_id, name="Empty Guild")
    empty_guild.voice_client = None
    empty_guild.get_channel = MagicMock(return_value=empty_channel)

    expired_guild = MagicMock(spec=discord.Guild, id=expired_guild_id, name="Expired Guild")
    expired_guild.voice_client = None

    async def fake_connect_human(*, self_deaf: bool = True, cls: Any = None) -> CustomPlayer:
        assert self_deaf is True
        assert cls is CustomPlayer
        human_guild.voice_client = restored_player
        return restored_player

    human_channel.connect = AsyncMock(side_effect=fake_connect_human)
    empty_channel.connect = AsyncMock()

    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.config.music.snapshot_restore_ttl = 1800
    guild_lookup: dict[int, discord.Guild] = {
        human_guild_id: human_guild,
        empty_guild_id: empty_guild,
        expired_guild_id: expired_guild,
    }
    bot.get_guild = MagicMock(side_effect=guild_lookup.get)
    bot.get_channel = MagicMock(return_value=None)
    bot.get_user = MagicMock(return_value=None)
    restored_player._bot = bot

    def _make_snapshot(gid: int, cid: int) -> str:
        return PlayerSnapshot(
            current_track=_make_real_track("enc-keep", "Keep Playing", requester=human_member),
            current_position=33_000.0,
            queue_tracks=[_make_real_track("enc-next", "Next Song", requester=human_member)],
            auto_queue_items=[],
            history_tracks=[],
            volume=85,
            is_paused=False,
            loop_mode=None,
            autoplay_enabled=True,
            auto_disconnect_enabled=True,
            auto_disconnect_timeout=300,
            np_message_allowed=True,
            trigger_channel_id=None,
            speed=1.0,
            pitch=1.0,
            rate=1.0,
            eq_bands={},
            guild_id=gid,
            channel_id=cid,
        ).to_json()

    async with db.get_session_context() as session:
        repo = PlayerSnapshotRepository(session)
        await repo.upsert_snapshot(
            guild_id=human_guild_id,
            channel_id=6001,
            trigger_channel_id=None,
            payload_json=_make_snapshot(human_guild_id, 6001),
            updated_at=now - timedelta(seconds=20),
        )
        await repo.upsert_snapshot(
            guild_id=empty_guild_id,
            channel_id=6002,
            trigger_channel_id=None,
            payload_json=_make_snapshot(empty_guild_id, 6002),
            updated_at=now - timedelta(seconds=10),
        )
        await repo.upsert_snapshot(
            guild_id=expired_guild_id,
            channel_id=6003,
            trigger_channel_id=None,
            payload_json=_make_snapshot(expired_guild_id, 6003),
            updated_at=now - timedelta(seconds=5000),
        )

    manager = PlayerManager(bot)
    restored_count = await manager.restore_persisted_snapshots(now=now)

    assert restored_count == 1
    human_channel.connect.assert_awaited_once()
    empty_channel.connect.assert_not_awaited()
    restored_player.play.assert_awaited_once()
    assert restored_player.play.await_args is not None
    assert restored_player.play.await_args.kwargs["start"] == 33_000

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSnapshotRepository(session)
        assert await repo.get_by_guild_id(human_guild_id) is not None
        assert await repo.get_by_guild_id(empty_guild_id) is None
        assert await repo.get_by_guild_id(expired_guild_id) is None
        await repo.delete_by_guild_id(human_guild_id)


@pytest.mark.asyncio
async def test_nameless_close_flushes_and_preserves_snapshot_while_normal_destroy_clears_it() -> None:
    guild_id = 424307
    handle = _make_player_for_guild(guild_id)
    player = handle.player
    player._is_connected = True
    player._paused = True
    player._last_position = 19_000
    player._last_update = 0.0
    player._previous = None
    player._is_current_track_autoplay = False
    player._sponsorblock_mode = "music"
    player._sponsorblock_categories = ()
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._filters = pomice.Filters()
    player._current = _make_real_track("enc-shutdown", "Shutdown Track")
    player.trigger_channel = MagicMock(spec=discord.TextChannel, id=7100)
    player.send_to_trigger_channel = AsyncMock()
    player.cancel_disconnect_timer = MagicMock()
    player.destroy = AsyncMock()

    bot = Nameless.__new__(Nameless)
    bot.config = NamelessConfig()
    bot.is_shutting_down = False
    bot.loop = asyncio.get_running_loop()

    with patch.object(MusicCommands, "connect_nodes", new=AsyncMock()):
        cog = MusicCommands(bot, nodes=[])
        cog._connect_task.cancel()  # type: ignore[union-attr]
        await asyncio.gather(cog._connect_task, return_exceptions=True)  # type: ignore[arg-type]

    fake_node = MagicMock()
    fake_node.players = {guild_id: player}
    cog.node_pool = MagicMock()
    cog.node_pool.nodes = {"primary": fake_node}
    cog.node_pool.disconnect = AsyncMock()

    async def fake_close(_self_bot: Any) -> None:
        return None

    with (
        patch.object(bot, "get_cog", return_value=cog),
        patch("nameless.nameless.commands.Bot.close", new=fake_close),
        patch("nameless.nameless.db.dispose", new=AsyncMock()),
    ):
        await bot.close()

    assert bot.is_shutting_down is True
    player.send_to_trigger_channel.assert_awaited_once()
    cog.node_pool.disconnect.assert_awaited_once()

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSnapshotRepository(session)
        row = await repo.get_by_guild_id(guild_id)
        assert row is not None
        restored = PlayerSnapshot.from_json(row.payload_json)
        assert restored.current_track is not None
        assert restored.current_track.track_id == "enc-shutdown"
        assert restored.current_position == 19_000.0

    # clearing outside shutdown (e.g., user disconnect or 4014 kick) removes the persisted row
    bot.is_shutting_down = False
    await cog._destroy_player_safely(player)

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSnapshotRepository(session)
        assert await repo.get_by_guild_id(guild_id) is None


async def test_disconnect_paths_clear_persisted_snapshot_while_shutdown_preserves_it() -> None:
    guild_id = 424308
    handle = _make_player_for_guild(guild_id)
    player = handle.player
    player._is_connected = True
    player._paused = False
    player._last_position = 12_000
    player._last_update = 0.0
    player._previous = None
    player._is_current_track_autoplay = False
    player._sponsorblock_mode = "off"
    player._sponsorblock_categories = ()
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._filters = pomice.Filters()
    player._current = _make_real_track("enc-dc", "Disconnect Track")
    player.destroy = AsyncMock()
    player.cancel_disconnect_timer = MagicMock()

    bot = Nameless.__new__(Nameless)
    bot.config = NamelessConfig()
    bot.is_shutting_down = False
    bot.loop = asyncio.get_running_loop()

    with patch.object(MusicCommands, "connect_nodes", new=AsyncMock()):
        cog = MusicCommands(bot, nodes=[])
        cog._connect_task.cancel()  # type: ignore[union-attr]
        await asyncio.gather(cog._connect_task, return_exceptions=True)  # type: ignore[arg-type]

    # 1. disconnect_player() removes persisted snapshot even before gateway voice state arrives
    await cog.player_manager.persist_player_snapshot(player)
    ctx = MagicMock(spec=commands.Context)
    ctx.guild = player.guild
    cog.player_manager.get_player = AsyncMock(return_value=player)
    assert await cog.player_manager.disconnect_player(ctx) is True
    async with db.get_session_context(commit=False) as session:
        assert await PlayerSnapshotRepository(session).get_by_guild_id(guild_id) is None

    # 2. Controller UI Disconnect button removes persisted snapshot directly
    await cog.player_manager.persist_player_snapshot(player)
    view = MusicControlView(player)
    interaction = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    disconnect_button = discord.utils.get(view.children, custom_id="disconnect")
    assert isinstance(disconnect_button, discord.ui.Button)
    await disconnect_button.callback(interaction)
    async with db.get_session_context(commit=False) as session:
        assert await PlayerSnapshotRepository(session).get_by_guild_id(guild_id) is None

    # 3. on_voice_state_update clears snapshot even if destroy() already removed player from node._players
    await cog.player_manager.persist_player_snapshot(player)
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=None)
    bot_member = MagicMock(spec=discord.Member, id=999999)
    bot_member.guild = player.guild
    before_state = MagicMock(spec=discord.VoiceState, channel=player.channel)
    after_state = MagicMock(spec=discord.VoiceState, channel=None)
    with patch.object(Nameless, "user", new=MagicMock(id=999999)):
        # while shutting down, voice teardown must preserve persisted snapshot
        bot.is_shutting_down = True
        await cog.on_voice_state_update(bot_member, before_state, after_state)
        async with db.get_session_context(commit=False) as session:
            assert await PlayerSnapshotRepository(session).get_by_guild_id(guild_id) is not None

        # outside shutdown, leaving voice clears persisted snapshot
        bot.is_shutting_down = False
        await cog.on_voice_state_update(bot_member, before_state, after_state)
        async with db.get_session_context(commit=False) as session:
            assert await PlayerSnapshotRepository(session).get_by_guild_id(guild_id) is None


@pytest.mark.parametrize(
    "first_module",
    [
        "nameless.command.music.player.custom_player",
        "nameless.command.music.player",
        "nameless.command.music.snapshots",
        "nameless.command.music.ui.embeds",
        "nameless.command.music.ui.views",
        "nameless.command.music.player_manager",
        "nameless.command.music",
        "nameless.command.test",
    ],
)
def test_music_modules_import_cleanly_in_any_order(first_module: str) -> None:
    targets = [
        first_module,
        "nameless.command.music.player.custom_player",
        "nameless.command.music.ui.views",
        "nameless.command.music.snapshots",
        "nameless.command.music.player_manager",
        "nameless.command.music",
        "nameless.command.test",
    ]
    script = "; ".join(f"import importlib; importlib.import_module({name!r})" for name in targets)
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"Import cycle from {first_module}: {result.stderr}"


async def test_player_manager_ui_hooks_drive_controller_and_inactivity_cleanup() -> None:
    guild_id = 424309
    handle = _make_player_for_guild(guild_id)
    player = handle.player
    player._is_connected = True
    player._paused = False
    player._last_position = 5_000
    player._last_update = 0.0
    player._previous = None
    player._is_current_track_autoplay = False
    player._sponsorblock_mode = "off"
    player._sponsorblock_categories = ()
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._filters = pomice.Filters()
    player._current = _make_real_track("enc-hooks", "Hooks Track")
    player.destroy = AsyncMock()
    player.cancel_disconnect_timer = MagicMock()
    player.send_to_trigger_channel = AsyncMock()

    bot = Nameless.__new__(Nameless)
    bot.config = NamelessConfig()
    bot.is_shutting_down = False
    bot.loop = asyncio.get_running_loop()

    manager = PlayerManager(bot)
    manager._apply_player_defaults(player)

    # controller construction and edit via attached UI hooks work without lazy imports
    view = player._prepare_view(None, make_controller=True)
    assert isinstance(view, MusicControlView)
    assert player._is_music_control_view(view) is True

    message = MagicMock(spec=discord.Message)
    message.edit = AsyncMock()
    await player.update_now_playing_embed(message=message, user=MagicMock(spec=discord.Member, display_name="User"))
    message.edit.assert_awaited_once()
    edit_kwargs = message.edit.await_args.kwargs
    assert isinstance(edit_kwargs["embed"], discord.Embed)
    assert isinstance(edit_kwargs["view"], MusicControlView)

    # inactivity timeout clears persisted snapshot via injected hook
    await manager.persist_player_snapshot(player)
    cast("Any", player.channel).members = []
    player._auto_disconnect_timeout = 0
    player._is_destroying = False
    with patch("nameless.command.music.player.custom_player.asyncio.sleep", new=AsyncMock()):
        await player._disconnect_after_timeout()

    player.send_to_trigger_channel.assert_awaited_once()
    player.destroy.assert_awaited_once()
    async with db.get_session_context(commit=False) as session:
        assert await PlayerSnapshotRepository(session).get_by_guild_id(guild_id) is None
