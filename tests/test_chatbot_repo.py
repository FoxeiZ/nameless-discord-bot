from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.config import NamelessConfig
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.models import ChatbotMessage, Guild
from nameless.db.repositories import (
    ChatbotMessageRepository,
    ChatbotSettingsRepository,
    ChatbotUserPrivacyRepository,
    GuildRepository,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture(scope="module")
def repo_db_path() -> Path:
    return Path("test_chatbot_repo.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_chatbot_db(repo_db_path: Path) -> AsyncGenerator[None, None]:
    if repo_db_path.exists():
        repo_db_path.unlink()

    await db.init(f"sqlite+aiosqlite:///{repo_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{repo_db_path}")
    yield
    await db.dispose()
    if repo_db_path.exists():
        repo_db_path.unlink()


@pytest.mark.asyncio
async def test_chatbot_settings_lifecycle():
    async with db.get_session_context() as session:
        guild_repo = GuildRepository(session)
        await guild_repo.create(Guild(Id=777))

        chatbot_repo = ChatbotSettingsRepository(session)

        # test get_or_create_settings
        settings = await chatbot_repo.get_or_create_settings(777)
        assert settings.GuildId == 777
        assert settings.ChannelId == 0

        # test set_channel
        updated = await chatbot_repo.set_channel(777, 999111)
        assert updated.ChannelId == 999111
        assert updated.IsEnabled is True

        # test set_trigger_names
        named = await chatbot_repo.set_trigger_names(777, ["botty", "friend"])
        assert named.TriggerNames == "botty,friend"

        # test disable_channel
        disabled = await chatbot_repo.disable_channel(777)
        assert disabled.ChannelId == 0
        assert disabled.IsEnabled is False

        # test set_require_opt_in
        opt_in_set = await chatbot_repo.set_require_opt_in(777, True)
        assert opt_in_set.RequireOptIn is True


@pytest.mark.asyncio
async def test_chatbot_user_privacy_lifecycle():
    async with db.get_session_context() as session:
        privacy_repo = ChatbotUserPrivacyRepository(session)

        # initially none
        empty = await privacy_repo.get_by_user_id(12345)
        assert empty is None

        # set opt in
        opted_in = await privacy_repo.set_user_opt_in(12345, is_opted_in=True)
        assert opted_in.Id == 12345
        assert opted_in.IsOptedIn is True

        # retrieve
        fetched = await privacy_repo.get_by_user_id(12345)
        assert fetched is not None
        assert fetched.IsOptedIn is True

        # set opt out
        opted_out = await privacy_repo.set_user_opt_in(12345, is_opted_in=False)
        assert opted_out.IsOptedIn is False

        # reset
        deleted = await privacy_repo.reset_user_privacy(12345)
        assert deleted is True

        # retrieve after reset
        assert await privacy_repo.get_by_user_id(12345) is None


@pytest.mark.asyncio
async def test_chatbot_message_persistence_lifecycle():
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)

        for i in range(5):
            await repo.add(
                ChatbotMessage(
                    Id=1000 + i,
                    ChannelId=555,
                    GuildId=123,
                    AuthorId=2000 if i % 2 == 0 else 3000,
                    AuthorName="Alice" if i % 2 == 0 else "Bob",
                    Content=f"message {i}",
                    IsBot=False,
                )
            )

        recent = await repo.get_recent(555, 3)
        assert [row.Content for row in recent] == ["message 2", "message 3", "message 4"]

        # duplicate ids are ignored
        dup = await repo.add(
            ChatbotMessage(Id=1000, ChannelId=555, GuildId=123, AuthorId=2000, AuthorName="Alice", Content="ignored")
        )
        assert dup.Content == "message 0"
        assert await repo.count() == 5

        # prune keeps only the newest two
        await repo.prune(555, 2)
        remaining = await repo.get_recent(555, 10)
        assert [row.Content for row in remaining] == ["message 3", "message 4"]

        # clear_user removes only that author's rows
        await repo.add(
            ChatbotMessage(Id=2000, ChannelId=555, GuildId=123, AuthorId=3000, AuthorName="Bob", Content="bob line")
        )
        # message 3 (AuthorId 3000) survives the prune, so two rows belong to user 3000
        removed = await repo.clear_user(3000)
        assert removed == 2
        assert all(row.AuthorId == 2000 for row in await repo.get_recent(555, 10))

        # clear_channel empties the channel
        await repo.clear_channel(555)
        assert await repo.get_recent(555, 10) == []


@pytest.mark.asyncio
async def test_chatbot_context_survives_restart():
    """A fresh cog instance hydrates prior turns from the same database."""
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(
            ChatbotMessage(Id=1, ChannelId=900, GuildId=123, AuthorId=1, AuthorName="Alice", Content="can you see the gif")
        )
        await repo.add(
            ChatbotMessage(
                Id=2, ChannelId=900, GuildId=123, AuthorId=99, AuthorName="Nameless", Content="yeah i see it", IsBot=True
            )
        )

    def make_cog() -> ChatbotCog:
        bot = MagicMock()
        bot.config = NamelessConfig()
        return ChatbotCog(bot)

    first = make_cog()
    await first._hydrate_channel(900)
    history = first.buffer.get_chat_messages(900)
    assert [turn["role"] for turn in history] == ["user", "assistant"]

    # a second instance with an empty buffer rehydrates the same context
    second = make_cog()
    assert second.buffer.get_chat_messages(900) == []
    await second._hydrate_channel(900)
    rehydrated = second.buffer.get_chat_messages(900)
    assert [turn["role"] for turn in rehydrated] == ["user", "assistant"]
    assert "can you see the gif" in rehydrated[0]["content"]


@pytest.mark.asyncio
async def test_chatbot_history_reset_clears_buffer_and_store():
    """The admin reset drops both the in-memory buffer and the persisted rows."""
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        for i in range(3):
            await repo.add(
                ChatbotMessage(
                    Id=5000 + i,
                    ChannelId=901,
                    GuildId=123,
                    AuthorId=1,
                    AuthorName="Alice",
                    Content=f"line {i}",
                )
            )

    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)

    await cog._hydrate_channel(901)
    assert cog.buffer.get_chat_messages(901) != []

    removed = await cog._clear_channel_history(901)

    assert removed == 3
    assert cog.buffer.get_chat_messages(901) == []
    assert 901 not in cog._hydrated_channels

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        assert await repo.get_recent(901, 10) == []

    # the channel re-hydrates cleanly afterwards
    await cog._hydrate_channel(901)
    assert cog.buffer.get_chat_messages(901) == []


@pytest.mark.asyncio
async def test_chatbot_history_reset_requires_admin():
    """A non-admin interaction is refused and no rows are touched."""
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(
            ChatbotMessage(Id=6000, ChannelId=902, GuildId=123, AuthorId=1, AuthorName="Alice", Content="keep me")
        )

    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.is_owner = AsyncMock(return_value=False)
    cog = ChatbotCog(bot)

    interaction = MagicMock()
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions.manage_guild = False
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()

    await cog.history_reset.callback(cog, interaction)

    interaction.response.send_message.assert_awaited_once()
    assert "Only server managers" in interaction.response.send_message.call_args[0][0]

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        assert len(await repo.get_recent(902, 10)) == 1
