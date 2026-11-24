from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord.ext import commands
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.player.presets import PRESETS, FilterPreset
from nameless.command.music.player_manager import PlayerManager
from nameless.config import NamelessConfig
from nameless.db import PlayerSettingsRepository, db
from nameless.db.migrations import upgrade_to_head

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

    from nameless.nameless import Nameless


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
        assert created.autoplay is True

        await repo.set_default_volume(guild_id, 75)
        await repo.set_default_eq_preset(guild_id, "bassboost")
        await repo.set_auto_pause(guild_id, False)
        await repo.set_autoplay(guild_id, False)

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSettingsRepository(session)
        loaded = await repo.get_by_guild_id(guild_id)
        assert loaded is not None
        assert loaded.default_volume == 75
        assert loaded.default_eq_preset == "bassboost"
        assert loaded.auto_pause is False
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
