from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from conftest import invoke_command
from discord.ext import commands
from nameless.command.honeypot import HoneypotCommand
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.models import Guild
from nameless.db.repositories import GuildRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture(scope="module")
def honeypot_db_path() -> Path:
    return Path("test_honeypot.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_honeypot_db(honeypot_db_path: Path) -> AsyncGenerator[None, None]:
    if honeypot_db_path.exists():
        honeypot_db_path.unlink()

    await db.init(f"sqlite+aiosqlite:///{honeypot_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{honeypot_db_path}")
    yield
    await db.dispose()
    if honeypot_db_path.exists():
        honeypot_db_path.unlink()


def _make_mock_message(
    *,
    guild_id: int | None = 111,
    channel_id: int = 222,
    author_id: int = 333,
    is_bot: bool = False,
    is_member: bool = True,
    webhook_id: int | None = None,
) -> MagicMock:
    msg = MagicMock(spec=discord.Message)
    msg.id = 999
    msg.webhook_id = webhook_id
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = channel_id
    msg.delete = AsyncMock()

    if guild_id is not None:
        guild = MagicMock(spec=discord.Guild)
        guild.id = guild_id
        msg.guild = guild
    else:
        msg.guild = None

    if is_member:
        author = MagicMock(spec=discord.Member)
        author.ban = AsyncMock()
    else:
        author = MagicMock(spec=discord.User)

    author.id = author_id
    author.bot = is_bot
    msg.author = author
    return msg


@pytest.mark.asyncio
async def test_honeypot_cog_load_and_cache() -> None:
    async with db.get_session_context() as session:
        guild_repo = GuildRepository(session)
        await guild_repo.create(Guild(Id=111, HoneypotChannelId=222))
        await guild_repo.create(Guild(Id=444, HoneypotChannelId=0))

    bot = MagicMock()
    cog = HoneypotCommand(bot)
    assert cog._active_honeypots == {}

    await cog.cog_load()
    assert cog._active_honeypots == {111: 222}


@pytest.mark.asyncio
async def test_honeypot_event_guards() -> None:
    bot = MagicMock()
    bot.user = MagicMock(spec=discord.ClientUser)
    bot.user.id = 12345
    cog = HoneypotCommand(bot)
    cog._active_honeypots = {111: 222}

    # direct message (no guild)
    dm_msg = _make_mock_message(guild_id=None)
    await cog.on_message(dm_msg)
    dm_msg.delete.assert_not_called()

    # bot message
    bot_msg = _make_mock_message(is_bot=True)
    await cog.on_message(bot_msg)
    bot_msg.delete.assert_not_called()

    # webhook message
    webhook_msg = _make_mock_message(webhook_id=777)
    await cog.on_message(webhook_msg)
    webhook_msg.delete.assert_not_called()

    # message from bot itself
    self_msg = _make_mock_message(author_id=12345)
    await cog.on_message(self_msg)
    self_msg.delete.assert_not_called()

    # message in different, non-honeypot channel
    safe_msg = _make_mock_message(channel_id=999)
    await cog.on_message(safe_msg)
    safe_msg.delete.assert_not_called()


@pytest.mark.asyncio
async def test_honeypot_trigger_deletes_and_bans() -> None:
    bot = MagicMock()
    bot.user = MagicMock(spec=discord.ClientUser)
    bot.user.id = 12345
    cog = HoneypotCommand(bot)
    cog._active_honeypots = {111: 222}

    bait_msg = _make_mock_message(guild_id=111, channel_id=222, author_id=555)
    await cog.on_message(bait_msg)

    # verifies message was deleted and author was banned
    bait_msg.delete.assert_awaited_once()
    assert isinstance(bait_msg.author, MagicMock)
    bait_msg.author.ban.assert_awaited_once_with(
        delete_message_days=0,
        reason="Chat in spam bait channel.",
    )


@pytest.mark.asyncio
async def test_honeypot_activate_and_deactivate() -> None:
    bot = MagicMock()
    cog = HoneypotCommand(bot)

    mock_channel = MagicMock(spec=discord.TextChannel)
    mock_channel.id = 888
    mock_channel.name = "spam-goes-here"
    mock_channel.mention = "<#888>"
    mock_channel.send = AsyncMock()
    mock_channel.delete = AsyncMock()

    mock_guild = MagicMock(spec=discord.Guild)
    mock_guild.id = 700
    mock_guild.create_text_channel = AsyncMock(return_value=mock_channel)
    mock_guild.get_channel = MagicMock(return_value=mock_channel)
    mock_guild.fetch_channel = AsyncMock(return_value=mock_channel)

    ctx = MagicMock(spec=commands.Context)
    ctx.guild = mock_guild
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    # activate
    await invoke_command(cog.honeypot, cog, ctx)
    assert cog._active_honeypots.get(700) == 888
    mock_guild.create_text_channel.assert_awaited_once()

    # duplicate activate rejected
    await invoke_command(cog.honeypot, cog, ctx)
    ctx.send.assert_called_with("You already activated the honeypot.")

    # deactivate
    await invoke_command(cog.deactivate, cog, ctx)
    assert 700 not in cog._active_honeypots
    mock_channel.delete.assert_awaited_once()

    # deactivate when already not found
    cog._active_honeypots[700] = 888
    mock_channel.delete.side_effect = discord.NotFound(MagicMock(), "Not found")
    await invoke_command(cog.deactivate, cog, ctx)
    assert 700 not in cog._active_honeypots
