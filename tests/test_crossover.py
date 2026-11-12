from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from nameless.command.crossover import CrossOverCommand
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.models import CrossChatConnection, CrossChatMessage, CrossChatRoom, Guild
from nameless.db.repositories import (
    CrossChatConnectionRepository,
    CrossChatMessageRepository,
    CrossChatRoomRepository,
    GuildRepository,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture(scope="module")
def crossover_db_path() -> Path:
    return Path("test_crossover.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_crossover_db(crossover_db_path: Path) -> AsyncGenerator[None, None]:
    if crossover_db_path.exists():
        crossover_db_path.unlink()

    await db.init(f"sqlite+aiosqlite:///{crossover_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{crossover_db_path}")
    yield
    await db.dispose()
    if crossover_db_path.exists():
        crossover_db_path.unlink()


def _make_mock_message(
    *,
    guild_id: int | None = 100,
    channel_id: int = 200,
    author_id: int = 300,
    is_bot: bool = False,
    webhook_id: int | None = None,
    content: str = "hello cross-chat",
) -> MagicMock:
    msg = MagicMock(spec=discord.Message)
    msg.id = 999
    msg.content = content
    msg.clean_content = content
    msg.webhook_id = webhook_id
    msg.stickers = []
    msg.attachments = []
    msg.embeds = []

    if guild_id is not None:
        guild = MagicMock(spec=discord.Guild)
        guild.id = guild_id
        guild.name = "Source Guild"
        guild.icon = None
        msg.guild = guild
    else:
        msg.guild = None

    author = MagicMock(spec=discord.Member)
    author.id = author_id
    author.global_name = "Alice"
    author.avatar = None
    author.bot = is_bot
    msg.author = author

    channel = MagicMock(spec=discord.TextChannel)
    channel.id = channel_id
    channel.name = "general"
    channel.send = AsyncMock()
    msg.channel = channel

    return msg


@pytest.mark.asyncio
async def test_crossover_event_guards() -> None:
    bot = MagicMock()
    bot.user = MagicMock(spec=discord.ClientUser)
    bot.user.id = 12345
    cog = CrossOverCommand(bot)

    # 1. dm (guild is None)
    dm_msg = _make_mock_message(guild_id=None)
    await cog.on_message(dm_msg)
    await cog.on_message_edit(dm_msg, dm_msg)
    await cog.on_message_delete(dm_msg)

    # 2. bot author
    bot_msg = _make_mock_message(is_bot=True)
    await cog.on_message(bot_msg)
    await cog.on_message_edit(bot_msg, bot_msg)
    await cog.on_message_delete(bot_msg)

    # 3. webhook message
    webhook_msg = _make_mock_message(webhook_id=888)
    await cog.on_message(webhook_msg)
    await cog.on_message_edit(webhook_msg, webhook_msg)
    await cog.on_message_delete(webhook_msg)

    # 4. bot self
    self_msg = _make_mock_message(author_id=12345)
    await cog.on_message(self_msg)
    await cog.on_message_edit(self_msg, self_msg)
    await cog.on_message_delete(self_msg)


@pytest.mark.asyncio
async def test_crossover_scoped_disconnect() -> None:
    async with db.get_session_context() as session:
        guild_repo = GuildRepository(session)
        await guild_repo.create(Guild(Id=10))
        await guild_repo.create(Guild(Id=20))
        await guild_repo.create(Guild(Id=30))

        room_repo = CrossChatRoomRepository(session)
        room = CrossChatRoom(GuildId=10, ChannelId=100)
        await room_repo.create(room)

        conn_repo = CrossChatConnectionRepository(session)
        # connect (10, 100) <-> (20, 200)
        await conn_repo.create(
            CrossChatConnection(
                RoomId=room.UUID, SourceGuildId=10, SourceChannelId=100, TargetGuildId=20, TargetChannelId=200
            )
        )
        await conn_repo.create(
            CrossChatConnection(
                RoomId=room.UUID, SourceGuildId=20, SourceChannelId=200, TargetGuildId=10, TargetChannelId=100
            )
        )
        # connect (10, 100) <-> (30, 300)
        await conn_repo.create(
            CrossChatConnection(
                RoomId=room.UUID, SourceGuildId=10, SourceChannelId=100, TargetGuildId=30, TargetChannelId=300
            )
        )
        await conn_repo.create(
            CrossChatConnection(
                RoomId=room.UUID, SourceGuildId=30, SourceChannelId=300, TargetGuildId=10, TargetChannelId=100
            )
        )

        # scoped disconnect of (20, 200)
        deleted = await conn_repo.delete_by_channel_and_room(20, 200, room.UUID)
        assert deleted == 2

        # verify (10, 100) <-> (30, 300) connections still exist
        remaining = await conn_repo.get_by_room(room.UUID)
        assert len(remaining) == 2
        assert all(c.SourceChannelId in (100, 300) for c in remaining)


@pytest.mark.asyncio
async def test_crossover_get_by_origin_message_and_relay() -> None:
    async with db.get_session_context() as session:
        msg_repo = CrossChatMessageRepository(session)
        chat_msg = CrossChatMessage(
            ConnectionId="conn-1",
            OriginMessageId=123456,
            ClonedMessageId=654321,
        )
        await msg_repo.create(chat_msg)

        found = await msg_repo.get_by_origin_message("conn-1", 123456)
        assert found is not None
        assert found.ClonedMessageId == 654321

        missing = await msg_repo.get_by_origin_message("conn-1", 999999)
        assert missing is None
