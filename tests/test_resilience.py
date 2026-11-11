from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands
from discord.ext import commands
from nameless.command.music.exceptions import MusicError
from nameless.config import NamelessConfig
from nameless.custom.cache import NamelessKeyCache
from nameless.nameless import Nameless


@pytest.mark.asyncio
async def test_key_cache_async_lifecycle(tmp_path: Path) -> None:
    cache_file = tmp_path / "test.cache"
    cache = NamelessKeyCache(cache_path=cache_file)

    # populate cold cache creates file
    await cache.async_populate_from_persistence()
    assert cache_file.exists()
    assert cache.cache == {}

    # add keys and yank to persistence
    cache.set_key("key1")
    cache.set_key("key2")
    assert cache.get_key("key1") is True
    assert cache.get_key("key3") is False

    await cache.async_yank_to_persistence()

    # read back in fresh instance
    new_cache = NamelessKeyCache(cache_path=cache_file)
    await new_cache.async_populate_from_persistence()
    assert new_cache.get_key("key1") is True
    assert new_cache.get_key("key2") is True
    assert new_cache.get_key("key3") is False

    # test invalidation
    new_cache.invalidate_key("key1")
    assert new_cache.get_key("key1") is False
    # invalidating non-existent key should not raise
    new_cache.invalidate_key("nonexistent")


@pytest.mark.asyncio
async def test_on_command_error_suppresses_local_handlers() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock()
    ctx.command.on_error = MagicMock()

    await bot.on_command_error(ctx, commands.CommandError("test error"))
    ctx.send.assert_not_called()


@pytest.mark.asyncio
async def test_on_command_error_suppresses_cog_handlers() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock(spec=[])  # no on_error
    ctx.cog = MagicMock(spec=commands.Cog)
    ctx.cog.has_error_handler.return_value = True

    await bot.on_command_error(ctx, commands.CommandError("test error"))
    ctx.send.assert_not_called()


@pytest.mark.asyncio
async def test_on_command_error_suppresses_music_errors() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock(spec=[])
    ctx.cog = None

    class CustomMusicError(MusicError):
        pass

    music_err = CustomMusicError("music playback failure")
    await bot.on_command_error(ctx, music_err)
    ctx.send.assert_not_called()


@pytest.mark.asyncio
async def test_on_command_error_handles_not_owner() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock(spec=[])
    ctx.cog = None
    ctx.author = "SneakyUser"
    ctx.send = AsyncMock()

    await bot.on_command_error(ctx, commands.NotOwner("Not owner"))
    ctx.send.assert_awaited_once_with("You do not have permission to use this command.")


@pytest.mark.asyncio
async def test_on_command_error_handles_user_input_error() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock(spec=[])
    ctx.cog = None
    ctx.send = AsyncMock()

    err = commands.BadArgument("Missing parameter foo")
    await bot.on_command_error(ctx, err)
    ctx.send.assert_awaited_once_with("Invalid command usage: Missing parameter foo")


@pytest.mark.asyncio
async def test_on_command_error_unhandled_sends_embed() -> None:
    bot = Nameless(config=NamelessConfig())
    ctx = MagicMock(spec=commands.Context)
    ctx.command = MagicMock(spec=[])
    ctx.cog = None
    ctx.send = AsyncMock()

    err = commands.CommandInvokeError(RuntimeError("Unexpected database crash"))
    await bot.on_command_error(ctx, err)
    ctx.send.assert_awaited_once()
    call_kwargs = ctx.send.call_args.kwargs
    assert "embed" in call_kwargs
    embed = call_kwargs["embed"]
    assert embed.title == "Command Error"


@pytest.mark.asyncio
async def test_on_app_command_error_music_error_suppression() -> None:
    bot = Nameless(config=NamelessConfig())
    interaction = MagicMock(spec=discord.Interaction)
    error = app_commands.CommandInvokeError(
        command=MagicMock(),
        e=MusicError("underlying music error"),
    )

    await bot.on_app_command_error(interaction, error)
    interaction.response.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_on_app_command_error_check_failure() -> None:
    bot = Nameless(config=NamelessConfig())
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = "TestUser"
    interaction.response.is_done.return_value = False
    interaction.response.send_message = AsyncMock()

    error = app_commands.CheckFailure("No perms")
    await bot.on_app_command_error(interaction, error)

    interaction.response.send_message.assert_awaited_once()
    call_kwargs = interaction.response.send_message.call_args.kwargs
    assert call_kwargs["ephemeral"] is True
    assert call_kwargs["embed"].title == "Application Command Error"
    assert "permission" in call_kwargs["embed"].description


@pytest.mark.asyncio
async def test_on_app_command_error_followup_when_done() -> None:
    bot = Nameless(config=NamelessConfig())
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user = "TestUser"
    interaction.response.is_done.return_value = True
    interaction.followup.send = AsyncMock()

    error = app_commands.AppCommandError("Boom")
    await bot.on_app_command_error(interaction, error)

    interaction.followup.send.assert_awaited_once()
    call_kwargs = interaction.followup.send.call_args.kwargs
    assert call_kwargs["ephemeral"] is True
    assert call_kwargs["embed"].title == "Application Command Error"
