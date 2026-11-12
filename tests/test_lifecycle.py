from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.owner import OwnerCommand
from nameless.config import NamelessConfig, NamelessDevConfig, nameless_config

from nameless import Nameless


def test_nameless_initialization_defaults() -> None:
    custom_config = NamelessConfig(
        dev=NamelessDevConfig(enabled=True, debug=True, server_sync_ids=[123456789]),
    )
    bot = Nameless(config=custom_config)

    assert bot.config is custom_config
    assert bot.is_shutting_down is False
    assert bot.start_time is None
    assert bot.config.dev.enabled is True
    assert bot.config.dev.debug is True


def test_default_config_is_the_single_module_level_instance() -> None:
    # a second instance here is the bug this guards against: two objects diverge silently
    bot = Nameless()

    assert bot.config is nameless_config


def test_nameless_does_not_reload_configuration() -> None:
    with patch("nameless.config.load_config", side_effect=AssertionError("load_config must not run twice")):
        bot = Nameless()

    assert bot.config is nameless_config


@pytest.mark.asyncio
async def test_owner_sync_command_global() -> None:
    bot = MagicMock(spec=Nameless)
    bot.tree = MagicMock()
    bot.tree.sync = AsyncMock(return_value=[MagicMock(), MagicMock()])

    cog = OwnerCommand(bot)
    cog.sync_commands.cog = cog
    ctx = MagicMock()
    ctx.bot = bot
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    await cog.sync_commands(ctx, scope="global")

    ctx.defer.assert_awaited_once_with(ephemeral=True)
    bot.tree.sync.assert_awaited_once_with()
    ctx.send.assert_awaited_once_with("Synced 2 command(s) globally.")


@pytest.mark.asyncio
async def test_owner_sync_command_current_guild() -> None:
    bot = MagicMock(spec=Nameless)
    bot.tree = MagicMock()
    bot.tree.copy_global_to = MagicMock()
    bot.tree.sync = AsyncMock(return_value=[MagicMock()])

    cog = OwnerCommand(bot)
    cog.sync_commands.cog = cog
    ctx = MagicMock()
    ctx.bot = bot
    ctx.guild = MagicMock(id=999888777)
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    await cog.sync_commands(ctx, scope="guild", copy_global=True)

    ctx.defer.assert_awaited_once_with(ephemeral=True)
    assert bot.tree.copy_global_to.call_count == 1
    assert bot.tree.sync.await_count == 1
    ctx.send.assert_awaited_once_with("Synced 1 command(s) to guild ID 999888777.")


@pytest.mark.asyncio
async def test_owner_sync_command_invalid_scope() -> None:
    bot = MagicMock(spec=Nameless)
    cog = OwnerCommand(bot)
    cog.sync_commands.cog = cog
    ctx = MagicMock()
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    await cog.sync_commands(ctx, scope="unsupported_scope")

    ctx.defer.assert_awaited_once_with(ephemeral=True)
    expected_msg = "Invalid scope 'unsupported_scope'. Use 'guild', 'global', or a numeric guild ID."
    ctx.send.assert_awaited_once_with(expected_msg)


@pytest.mark.asyncio
async def test_owner_sync_command_dm_guild_scope_rejected() -> None:
    bot = MagicMock(spec=Nameless)
    cog = OwnerCommand(bot)
    cog.sync_commands.cog = cog
    ctx = MagicMock()
    ctx.guild = None
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    await cog.sync_commands(ctx, scope="guild")

    ctx.defer.assert_awaited_once_with(ephemeral=True)
    ctx.send.assert_awaited_once_with("Cannot sync to current guild from a direct message.")


@pytest.mark.asyncio
async def test_setup_hook_syncs_dev_guilds_when_dev_enabled() -> None:
    dev_config = NamelessConfig(
        dev=NamelessDevConfig(enabled=True, server_sync_ids=[111222333]),
    )
    bot = Nameless(config=dev_config)
    bot.tree.copy_global_to = MagicMock()
    bot.tree.sync = AsyncMock(return_value=[])

    with (
        patch("nameless.nameless.db.init", new_callable=AsyncMock) as mock_db_init,
        patch("nameless.nameless.upgrade_to_head", new_callable=AsyncMock),
        patch("nameless.nameless.nameless_cache.async_populate_from_persistence", new_callable=AsyncMock),
        patch.object(bot, "_register_commands", new_callable=AsyncMock),
    ):
        await bot.setup_hook()

        mock_db_init.assert_awaited_once_with(database_url="sqlite+aiosqlite:///nameless.db", echo=False)
        bot.tree.copy_global_to.assert_called_once()
        bot.tree.sync.assert_awaited_once()


@pytest.mark.asyncio
async def test_setup_hook_skips_tree_sync_in_production() -> None:
    prod_config = NamelessConfig(
        dev=NamelessDevConfig(enabled=False),
    )
    bot = Nameless(config=prod_config)
    bot.tree.copy_global_to = MagicMock()
    bot.tree.sync = AsyncMock()

    with (
        patch("nameless.nameless.db.init", new_callable=AsyncMock),
        patch("nameless.nameless.upgrade_to_head", new_callable=AsyncMock),
        patch("nameless.nameless.nameless_cache.async_populate_from_persistence", new_callable=AsyncMock),
        patch.object(bot, "_register_commands", new_callable=AsyncMock),
    ):
        await bot.setup_hook()

        bot.tree.copy_global_to.assert_not_called()
        bot.tree.sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_nameless_close_sets_shutdown_flag() -> None:
    bot = Nameless(config=NamelessConfig())

    with (
        patch("nameless.nameless.db.dispose", new_callable=AsyncMock) as mock_dispose,
        patch("nameless.nameless.nameless_cache.async_yank_to_persistence", new_callable=AsyncMock) as mock_cache,
        patch("discord.ext.commands.Bot.close", new_callable=AsyncMock) as mock_super_close,
    ):
        await bot.close()

        assert bot.is_shutting_down is True
        mock_dispose.assert_awaited_once()
        mock_cache.assert_awaited_once()
        mock_super_close.assert_awaited_once()
