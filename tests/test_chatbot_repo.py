from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from conftest import invoke_command
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.chatbot.models import CachedMessage, ChatTurn, GuildChatbotState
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
        assert json.loads(settings.ChimeWords) == {}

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

        # chime words round-trip as a JSON object
        chime = await chatbot_repo.set_chime_words(777, {"what": 5, "huh": 8})
        assert json.loads(chime.ChimeWords) == {"what": 5, "huh": 8}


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
            ChatbotMessage(
                Id=1, ChannelId=900, GuildId=123, AuthorId=1, AuthorName="Alice", Content="can you see the gif"
            )
        )
        await repo.add(
            ChatbotMessage(
                Id=2,
                ChannelId=900,
                GuildId=123,
                AuthorId=99,
                AuthorName="Nameless",
                Content="yeah i see it",
                IsBot=True,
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
    assert 901 not in cog._hydrate_tasks
    assert 901 in cog._skip_catch_up

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        assert await repo.get_recent(901, 10) == []

    # the channel re-hydrates cleanly afterwards, but never refills from Discord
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

    await invoke_command(cog.history_reset, cog, interaction)

    interaction.response.send_message.assert_awaited_once()
    assert "Only server managers" in interaction.response.send_message.call_args[0][0]

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        assert len(await repo.get_recent(902, 10)) == 1


def _image_urls_in(history: list[ChatTurn]) -> list[str]:
    urls: list[str] = []
    for turn in history:
        content = turn["content"]
        if isinstance(content, list):
            urls.extend(part["image_url"]["url"] for part in content if part["type"] == "image_url")
    return urls


@pytest.mark.asyncio
async def test_chatbot_attachment_urls_and_reply_id_survive_a_restart():
    """Persisted image metadata round-trips, so the context rules survive a restart."""
    cached = CachedMessage(
        message_id=7000,
        author_id=1,
        author_name="Alice",
        content="nice pic",
        timestamp=datetime(2026, 11, 14, 12, 0, tzinfo=UTC),
        reply_to_name="Bob",
        reply_to_message_id=6999,
        attachment_urls=["https://cdn.example/a.png", "https://cdn.example/b.png"],
    )

    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(ChatbotCog._cached_to_row(cached, channel_id=903, guild_id=123))
        rows = await repo.get_recent(903, 10)
        assert await repo.count_channel(903) == 1

    restored = ChatbotCog._row_to_cached(rows[0])
    assert restored.attachment_urls == ["https://cdn.example/a.png", "https://cdn.example/b.png"]
    assert restored.reply_to_message_id == 6999
    assert restored.reply_to_name == "Bob"

    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    await cog._hydrate_channel(903)
    history = cog.buffer.get_chat_messages(903)
    assert _image_urls_in(history) == ["https://cdn.example/a.png", "https://cdn.example/b.png"]


@pytest.mark.asyncio
async def test_chatbot_history_preview_is_ephemeral_and_shows_context():
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(
            ChatbotMessage(
                Id=9040,
                ChannelId=904,
                GuildId=123,
                AuthorId=1,
                AuthorName="Alice",
                Content="look at this",
                AttachmentUrls="https://cdn.example/preview.png",
            )
        )
        await repo.add(
            ChatbotMessage(
                Id=9041,
                ChannelId=904,
                GuildId=123,
                AuthorId=2,
                AuthorName="Bob",
                Content="nice one",
            )
        )

    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.is_owner = AsyncMock(return_value=True)
    cog = ChatbotCog(bot)

    interaction = MagicMock()
    interaction.guild_id = 123
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions.manage_guild = True
    interaction.response.send_message = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=904, is_enabled=True)
    with patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state):
        await invoke_command(cog.history_preview, cog, interaction)

    interaction.response.send_message.assert_awaited_once()
    kwargs = interaction.response.send_message.call_args.kwargs
    assert kwargs["ephemeral"] is True

    embed: discord.Embed = kwargs["embed"]
    assert embed.description is not None
    assert "[image: preview.png, not cached]" in embed.description
    fields = {field.name: field.value for field in embed.fields}
    assert fields["Buffered Lines"] == "2"
    assert fields["Stored Rows"] == "2"
    assert fields["Images"] == "1 embedded, 0 collapsed"
    payload = fields["Payload"]
    assert payload is not None
    assert "chars text" in payload
    assert "1 image(s) not cached" in payload
    assert embed.footer.text is not None
    assert "collapsed" in embed.footer.text


@pytest.mark.asyncio
async def test_chatbot_chime_commands_persist_words():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.is_owner = AsyncMock(return_value=True)
    cog = ChatbotCog(bot)

    interaction = MagicMock()
    interaction.guild_id = 321
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions.manage_guild = True
    interaction.response.send_message = AsyncMock()

    await invoke_command(cog.chime_add, cog, interaction, "What", 5)

    interaction.response.send_message.assert_awaited_once()
    assert cog._guild_cache[321].chime_words == {"what": 5}

    async with db.get_session_context() as session:
        repo = ChatbotSettingsRepository(session)
        settings = await repo.get_by_guild_id(321)
        assert settings is not None
        assert json.loads(settings.ChimeWords) == {"what": 5}

    interaction.response.send_message.reset_mock()
    await invoke_command(cog.chime_remove, cog, interaction, "what")

    assert cog._guild_cache[321].chime_words == {}

    async with db.get_session_context() as session:
        repo = ChatbotSettingsRepository(session)
        settings = await repo.get_by_guild_id(321)
        assert settings is not None
        assert json.loads(settings.ChimeWords) == {}


@pytest.mark.asyncio
async def test_chatbot_message_update_attachments_records_a_late_preview():
    async with db.get_session_context() as session:
        repo = ChatbotMessageRepository(session)
        await repo.add(
            ChatbotMessage(
                Id=990001,
                ChannelId=990,
                GuildId=123,
                AuthorId=1,
                AuthorName="Alice",
                Content="https://example.invalid/gif",
            )
        )

        assert await repo.update_attachments(990001, ["https://cdn.example/x.webp"]) is True
        stored = await repo.get_by_id(990001)
        assert stored is not None
        assert stored.AttachmentUrls == "https://cdn.example/x.webp"
        assert await repo.update_attachments(990001, ["https://cdn.example/x.webp"]) is False
        assert await repo.update_attachments(990002, ["https://cdn.example/y.webp"]) is False

        await repo.clear_channel(990)
