from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.exceptions import AutoplayDisabledError, InvalidParameterError, InvalidVolumeError
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.player.presets import PRESETS
from nameless.command.music.player_manager import PlayerManager
from nameless.config import NamelessConfig
from nameless.db import PlayerSettingsRepository, db
from nameless.db.migrations import upgrade_to_head

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@dataclass
class MockSettingsPlayer:
    player: CustomPlayer
    refresh_auto_queue: AsyncMock
    update_now_playing_embed: AsyncMock


@pytest.fixture(scope="module")
def settings_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("music_settings_cmd_db") / "music_settings.db"


@pytest.fixture(scope="module")
async def migrated_settings_db(settings_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{settings_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _make_settings_player() -> MockSettingsPlayer:
    player = CustomPlayer.__new__(CustomPlayer)
    player.queue = CustomQueue()
    player._autoplay_enabled = False
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player._auto_pause_enabled = True
    player._inactive_disconnect_task = None
    player._is_connected = True
    player._paused = False
    player._current = None
    player._volume = 100
    player.eq_bands = {}
    player.start_disconnect_timer = MagicMock()

    refresh_auto_queue = AsyncMock()
    update_now_playing_embed = AsyncMock()
    player.refresh_auto_queue = refresh_auto_queue
    player.update_now_playing_embed = update_now_playing_embed
    return MockSettingsPlayer(
        player=player,
        refresh_auto_queue=refresh_auto_queue,
        update_now_playing_embed=update_now_playing_embed,
    )


def _make_cog_with_player(player: CustomPlayer | None = None) -> MusicCommands:
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.config = NamelessConfig()
    cog.player_manager = MagicMock()
    if player is not None:
        cog.player_manager.get_or_create_player = AsyncMock(return_value=player)
    return cog


def _make_ctx(guild_id: int = 515151) -> Any:
    ctx: Any = MagicMock(spec=commands.Context)
    ctx.guild = MagicMock(spec=discord.Guild)
    ctx.guild.id = guild_id
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()
    return ctx


async def _invoke_callback(cmd: Any, cog: MusicCommands, ctx: Any, **kwargs: Any) -> None:
    await cmd.callback(cog, ctx, **kwargs)


@pytest.mark.asyncio
async def test_music_command_tree_headroom_and_settings_subgroup() -> None:
    top_level_children = [cmd for cmd in MusicCommands.__cog_commands__ if cmd.parent is None]
    child_names = {cmd.name for cmd in top_level_children}

    assert len(top_level_children) < 25
    assert "settings" in child_names
    assert "autoplay" not in child_names
    assert "auto_disconnect" not in child_names

    settings_group = next(cmd for cmd in top_level_children if cmd.name == "settings")
    assert isinstance(settings_group, commands.HybridGroup)
    subcommand_names = {sub.name for sub in settings_group.commands}
    assert subcommand_names == {"autoplay", "autoplay_refresh", "auto_disconnect", "defaults", "sponsorblock"}

    # verify Discord app_command payload serialization via a real CommandTree
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    cog = _make_cog_with_player()
    await bot.add_cog(cog)

    music_app_cmd = bot.tree.get_command("music")
    assert music_app_cmd is not None
    payload = music_app_cmd.to_dict(bot.tree)
    options = payload.get("options", [])
    assert len(options) < 25

    settings_option = next(opt for opt in options if opt["name"] == "settings")
    assert settings_option["type"] == discord.AppCommandOptionType.subcommand_group.value
    sub_options = {opt["name"]: opt for opt in settings_option["options"]}
    assert set(sub_options) == {"autoplay", "autoplay_refresh", "auto_disconnect", "defaults", "sponsorblock"}

    defaults_params = {param["name"]: param for param in sub_options["defaults"]["options"]}
    eq_choices = {choice["value"] for choice in defaults_params["eq_preset"]["choices"]}
    assert eq_choices == {"none", *PRESETS.keys()}


@pytest.mark.asyncio
async def test_settings_autoplay_and_refresh_commands() -> None:
    handle = _make_settings_player()
    player = handle.player
    cog = _make_cog_with_player(player)
    ctx = _make_ctx()

    # omit enabled -> toggles False to True and refreshes auto queue
    await _invoke_callback(MusicCommands.settings_autoplay, cog, ctx)
    assert player.is_autoplay_enabled is True
    handle.refresh_auto_queue.assert_awaited_once()
    handle.update_now_playing_embed.assert_awaited_once()
    assert "enabled" in (ctx.send.call_args.kwargs["embed"].description or "")

    # explicit False disables without refreshing auto queue
    handle.refresh_auto_queue.reset_mock()
    handle.update_now_playing_embed.reset_mock()
    await _invoke_callback(MusicCommands.settings_autoplay, cog, ctx, enabled=False)
    assert player.is_autoplay_enabled is False
    handle.refresh_auto_queue.assert_not_awaited()
    handle.update_now_playing_embed.assert_awaited_once()

    # refresh raises AutoplayDisabledError pointing to /music settings autoplay
    with pytest.raises(AutoplayDisabledError, match="/music settings autoplay"):
        await _invoke_callback(MusicCommands.settings_autoplay_refresh, cog, ctx)

    # enable autoplay, but no current track -> sends No Track embed
    player.set_autoplay(True)
    ctx.send.reset_mock()
    await _invoke_callback(MusicCommands.settings_autoplay_refresh, cog, ctx)
    assert "No Track" in (ctx.send.call_args.kwargs["embed"].title or "")

    # with an active track -> refreshes auto queue and updates NP embed
    player._current = MagicMock(spec=pomice.Track)
    handle.refresh_auto_queue.reset_mock()
    handle.update_now_playing_embed.reset_mock()
    await _invoke_callback(MusicCommands.settings_autoplay_refresh, cog, ctx)
    handle.refresh_auto_queue.assert_awaited_once()
    handle.update_now_playing_embed.assert_awaited_once()


@pytest.mark.asyncio
async def test_settings_auto_disconnect_command() -> None:
    handle = _make_settings_player()
    player = handle.player
    cog = _make_cog_with_player(player)
    ctx = _make_ctx()

    # omit both args -> toggles True to False
    await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx)
    assert player.is_auto_disconnect_enabled is False

    # positive timeout enables and updates timeout
    await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx, timeout=120)
    assert player.is_auto_disconnect_enabled is True
    assert player._auto_disconnect_timeout == 120

    # timeout=0 disables auto-disconnect while preserving the last positive timeout
    await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx, timeout=0)
    assert player.is_auto_disconnect_enabled is False
    assert player._auto_disconnect_timeout == 120

    # explicit enabled=True re-enables with the preserved timeout
    await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx, enabled=True)
    assert player.is_auto_disconnect_enabled is True
    assert player._auto_disconnect_timeout == 120

    # negative timeout rejected
    with pytest.raises(InvalidParameterError, match="Must be 0 or positive"):
        await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx, timeout=-5)

    # contradictory enabled=True with timeout=0 rejected
    with pytest.raises(InvalidParameterError, match="Timeout must be positive"):
        await _invoke_callback(MusicCommands.settings_auto_disconnect, cog, ctx, enabled=True, timeout=0)


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_settings_db")
async def test_settings_defaults_persists_reads_and_applies_on_connect() -> None:
    guild_id = 616161
    cog = _make_cog_with_player()
    cog.bot.config.music.auto_pause = False
    ctx = _make_ctx(guild_id=guild_id)

    # initial read without DB row reflects config defaults
    await _invoke_callback(MusicCommands.settings_defaults, cog, ctx)
    embed = ctx.send.call_args.kwargs["embed"]
    fields = {field.name: field.value for field in embed.fields}
    assert fields["Default Volume"] == "**100%**"
    assert fields["Default EQ Preset"] == "None (Flat)"
    assert fields["Auto-Pause"] == "Disabled"
    assert fields["Auto-Disconnect"] == "Enabled"
    assert fields["Autoplay"] == "Enabled"

    # invalid volume raises InvalidVolumeError before touching DB
    with pytest.raises(InvalidVolumeError):
        await _invoke_callback(MusicCommands.settings_defaults, cog, ctx, volume=250)

    # persist custom guild defaults
    await _invoke_callback(
        MusicCommands.settings_defaults,
        cog,
        ctx,
        volume=70,
        eq_preset="bassboost",
        auto_pause=True,
        auto_disconnect=False,
        autoplay=False,
    )
    updated_embed = ctx.send.call_args.kwargs["embed"]
    assert "Updated" in (updated_embed.title or "")

    async with db.get_session_context(commit=False) as session:
        repo = PlayerSettingsRepository(session)
        stored = await repo.get_by_guild_id(guild_id)
        assert stored is not None
        assert stored.default_volume == 70
        assert stored.default_eq_preset == "bassboost"
        assert stored.auto_pause is True
        assert stored.auto_disconnect is False
        assert stored.autoplay is False

    # verify PlayerManager applies persisted settings from /music settings defaults
    manager = PlayerManager(cog.bot)
    player_handle = _make_settings_player()
    player = player_handle.player
    player._guild = MagicMock(spec=discord.Guild, id=guild_id, name="Test Guild")
    player._logger = logging.getLogger("test.settings.defaults")
    set_volume_mock = AsyncMock()
    apply_preset_mock = AsyncMock()
    player.set_volume = set_volume_mock
    player.apply_preset = apply_preset_mock
    await manager._apply_guild_settings(player)
    assert player.is_auto_pause_enabled is True
    assert player.is_auto_disconnect_enabled is False
    assert player.is_autoplay_enabled is False
    set_volume_mock.assert_awaited_once_with(70)
    apply_preset_mock.assert_awaited_once_with("bassboost")

    # eq_preset="none" clears persisted preset back to None
    await _invoke_callback(MusicCommands.settings_defaults, cog, ctx, eq_preset="none")
    cleared_embed = ctx.send.call_args.kwargs["embed"]
    cleared_fields = {field.name: field.value for field in cleared_embed.fields}
    assert cleared_fields["Default EQ Preset"] == "None (Flat)"

    # clean up row
    async with db.get_session_context() as session:
        await PlayerSettingsRepository(session).delete_by_guild_id(guild_id)
