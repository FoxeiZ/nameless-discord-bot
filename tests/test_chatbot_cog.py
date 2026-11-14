from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from nameless.command.chatbot.cog import ChatbotCog, _context_stats, _format_context_preview
from nameless.command.chatbot.models import ChatTurn, GuildChatbotState
from nameless.command.chatbot.service import ChatbotReply
from nameless.config import (
    NamelessChatbotChimeConfig,
    NamelessChatbotConfig,
    NamelessChatbotToolsConfig,
    NamelessConfig,
)


@pytest.fixture(autouse=True)
def _disable_persistence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep these tests as pure response-logic units with no database.

    ``on_message`` now hydrates and persists through the shared engine; these tests
    construct a cog with a mock bot and no ``db.init``, so both are stubbed out.
    Persistence itself is covered by tests/test_chatbot_repo.py.
    """

    async def _noop(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(ChatbotCog, "_hydrate_channel", _noop)
    monkeypatch.setattr(ChatbotCog, "_persist_message", _noop)


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_bots():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = True
    message.guild = MagicMock()

    with patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock) as mock_state:
        await cog.on_message(message)
        mock_state.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_wrong_channel():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 999  # not active channel

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock) as mock_gen,
    ):
        await cog.on_message(message)
        mock_gen.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_direct_mention_responds():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hey friend"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()
    message.channel.send = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hey! how is it going?")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("hey! how is it going?", mention_author=False)


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_followup_responds():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    # follow-up message without mention or trigger name
    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "what's on your mind?"
    message.mentions = []
    message.reference = None
    message.reply = AsyncMock()
    message.channel.send = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="just chilling")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("just chilling", mention_author=False)
        assert 555 in cog._active_sessions
        assert cog._active_sessions[555][0] == 2000


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_interrupted_by_another_user():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 3000  # different user
    message.channel.id = 555
    message.clean_content = "hello everyone"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        # force the ambient chime-in roll to fail so the assertion is deterministic;
        # otherwise this test flakes on the default 5% chime_in_chance
        patch("nameless.command.chatbot.cog.random.random", return_value=1.0),
    ):
        # different user speaks, so active session should be cleared and message ignored (ambient 0%)
        assert cog._should_respond(message, state) is False
        assert 555 not in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_survives_reply_to_human():
    """Replying to another human mid-session must not end the conversation.

    Regression: the session rule used to clear itself whenever a message was a reply
    to anyone other than the bot, so a mid-conversation reply to a friend fell silent.
    """
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)

    human = MagicMock(spec=discord.Member)
    human.id = 3000
    human.bot = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.channel.id = 555
    message.clean_content = "here's the gif"
    message.mentions = []
    ref = MagicMock()
    resolved = MagicMock(spec=discord.Message)
    resolved.author.id = 3000  # replying to a human, not the bot
    ref.resolved = resolved
    message.reference = ref

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with patch("time.monotonic", return_value=100010.0):
        assert cog._should_respond(message, state) is True
        assert 555 in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_cleared_when_addressing_another_human():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)

    human = MagicMock(spec=discord.Member)
    human.id = 3000
    human.bot = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.channel.id = 555
    message.clean_content = "hey <@3000> look"
    message.mentions = [human]
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch("nameless.command.chatbot.cog.random.random", return_value=1.0),
    ):
        assert cog._should_respond(message, state) is False
        assert 555 not in cog._active_sessions


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_survives_silence():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "bye!"
    message.mentions = []
    message.reference = None

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch("time.monotonic", return_value=100010.0),
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=None),
    ):
        await cog.on_message(message)

    # a silent reply must not end the conversation
    assert 555 in cog._active_sessions
    assert cog._active_sessions[555][0] == 2000


@pytest.mark.asyncio
async def test_chatbot_cog_session_stamp_uses_message_time():
    """The window is stamped before generation, so a slow reply does not extend it."""
    bot, cog = _build_cog()
    cog._active_sessions[555] = (2000, 1000.0)

    message = _make_message(9100, "<@1000> hi", mentions=[bot.user])
    clock = {"now": 1020.0}

    async def slow_generate(history: list[ChatTurn], bot_name: str) -> ChatbotReply:
        clock["now"] = 1100.0
        return ChatbotReply(text="hey")

    with (
        patch("nameless.command.chatbot.cog.time.monotonic", side_effect=lambda: clock["now"]),
        patch.object(cog.service, "generate_response", side_effect=slow_generate),
        patch.object(cog, "_send_chunked_reply", new_callable=AsyncMock, return_value=9101),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog._respond(message, 123)

    assert cog._active_sessions[555] == (2000, 1020.0)


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_opt_out_drops_ambient_messages():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "some ambient chat"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=False)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_opt_out_direct_mention_replies_with_notice():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = False

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hello"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=False)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()
        message.reply.assert_awaited_once()
        assert "excluded from AI processing" in message.reply.call_args[0][0]


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_strict_mode_blocks_unregistered_users():
    bot = MagicMock()
    bot.config = NamelessConfig()
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = None

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "hello"
    message.mentions = []
    message.reference = None

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.buffer, "add_message") as mock_add,
    ):
        await cog.on_message(message)
        mock_add.assert_not_called()


@pytest.mark.asyncio
async def test_chatbot_cog_privacy_strict_mode_allows_opted_in_users():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.clean_content = "<@1000> hello"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hello!")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        message.reply.assert_awaited_once_with("hello!", mention_author=False)


def _build_cog() -> tuple[MagicMock, ChatbotCog]:
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user
    cog = ChatbotCog(bot)
    return bot, cog


def _build_chime_cog(*, base: float = 0.2, cap: float = 0.8) -> ChatbotCog:
    bot = MagicMock()
    bot.config = NamelessConfig(
        chatbot=NamelessChatbotConfig(chime=NamelessChatbotChimeConfig(chime_in_chance=base, chime_max_chance=cap))
    )
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.name = "huahua"
    bot_user.display_name = "huahua"
    bot.user = bot_user
    return ChatbotCog(bot)


def _make_message(
    message_id: int,
    content: str,
    *,
    channel_id: int = 555,
    mentions: list[discord.ClientUser] | None = None,
    image_url: str | None = None,
) -> MagicMock:
    message = MagicMock(spec=discord.Message)
    message.id = message_id
    message.author.bot = False
    message.author.id = 2000
    message.author.display_name = "Alice"
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = channel_id
    message.channel.send = AsyncMock()
    message.clean_content = content
    message.mentions = list(mentions or [])
    message.reference = None
    message.created_at = datetime.now(UTC)
    message.reply = AsyncMock(return_value=MagicMock(id=message_id + 1000))

    attachments = []
    if image_url is not None:
        attachment = MagicMock()
        attachment.url = image_url
        attachment.content_type = "image/png"
        attachments.append(attachment)
    message.attachments = attachments
    message.embeds = []

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx
    return message


def _image_urls_in(history: list[ChatTurn]) -> list[str]:
    urls: list[str] = []
    for turn in history:
        content = turn["content"]
        if isinstance(content, list):
            urls.extend(part["image_url"]["url"] for part in content if part["type"] == "image_url")
    return urls


def _reference(message_id: int | None, resolved: discord.Message | None = None) -> MagicMock:
    reference = MagicMock()
    reference.message_id = message_id
    reference.resolved = resolved
    return reference


def _sent_history(mock_generate: AsyncMock) -> list[ChatTurn]:
    call = mock_generate.await_args
    assert call is not None
    return cast("list[ChatTurn]", call.args[0])


@pytest.mark.asyncio
async def test_chatbot_cog_fetches_and_embeds_out_of_buffer_image():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(7001, "<@1000> what is this", mentions=[bot.user])
    message.reference = _reference(42)
    fetched = _make_message(42, "old picture", image_url="https://cdn.example/old.png")
    message.channel.fetch_message = AsyncMock(return_value=fetched)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="nice pic")) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

        message.channel.fetch_message.assert_awaited_once_with(42)
        history = _sent_history(mock_gen)

    assert _image_urls_in(history) == ["https://cdn.example/old.png"]


@pytest.mark.asyncio
async def test_chatbot_cog_skips_fetch_when_referenced_message_is_buffered():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True
    cog.buffer.add_message(_make_message(42, "already here", image_url="https://cdn.example/here.png"))

    message = _make_message(7002, "<@1000> look again", mentions=[bot.user])
    message.reference = _reference(42)
    message.channel.fetch_message = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="i see it")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.fetch_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_skips_fetch_without_reference_id():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(7003, "<@1000> hello", mentions=[bot.user])
    message.reference = _reference(None)
    message.channel.fetch_message = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi")) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.fetch_message.assert_not_awaited()
    assert _image_urls_in(_sent_history(mock_gen)) == []


@pytest.mark.asyncio
async def test_chatbot_cog_uses_resolved_reference_without_a_fetch():
    """A resolved reference is already in the gateway payload, so no REST call is needed."""
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    resolved = _make_message(44, "just text")
    message = _make_message(7004, "<@1000> look", mentions=[bot.user])
    message.reference = _reference(44, resolved)
    message.channel.fetch_message = AsyncMock()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="ok")) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.fetch_message.assert_not_awaited()
    assert _image_urls_in(_sent_history(mock_gen)) == []


@pytest.mark.asyncio
async def test_chatbot_cog_fetches_when_resolved_reference_has_no_image():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(7005, "<@1000> and this one", mentions=[bot.user])
    message.reference = _reference(45)
    fetched = _make_message(45, "no image here")
    message.channel.fetch_message = AsyncMock(return_value=fetched)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="ok")) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.fetch_message.assert_awaited_once_with(45)
    assert _image_urls_in(_sent_history(mock_gen)) == []


@pytest.mark.asyncio
async def test_chatbot_cog_serializes_generation_per_channel():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    first_message = _make_message(8001, "<@1000> first", mentions=[bot.user])
    second_message = _make_message(8002, "<@1000> second", mentions=[bot.user])

    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_generate(history: list[ChatTurn], bot_name: str) -> ChatbotReply:
        started.set()
        await release.wait()
        return ChatbotReply(text="a reply")

    real_sleep = asyncio.sleep

    async def fast_sleep(delay: float) -> None:
        await real_sleep(0)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", side_effect=slow_generate) as mock_gen,
        patch.object(cog, "_send_chunked_reply", new_callable=AsyncMock, return_value=9000),
        patch("asyncio.sleep", side_effect=fast_sleep),
    ):
        first = asyncio.create_task(cog.on_message(first_message))
        await asyncio.wait_for(started.wait(), timeout=2)

        second = asyncio.create_task(cog.on_message(second_message))
        await real_sleep(0.05)

        # the second message waits on the channel lock, so only one generation is in flight
        assert mock_gen.await_count == 1

        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=2)

        assert mock_gen.await_count == 2


def test_format_context_preview_marks_embedded_images():
    history: list[ChatTurn] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look [sent an image]"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/a.png"}},
            ],
        }
    ]

    text = _format_context_preview(history)

    assert "**1. user**" in text
    assert "[image: a.png, not cached]" in text
    assert "[sent an image]" in text


def test_format_context_preview_reports_cached_size():
    history: list[ChatTurn] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/a.png?size=large"}},
            ],
        }
    ]

    text = _format_context_preview(history, lambda url: 4096)

    assert "[image: a.png, ~4 KB base64]" in text


def test_context_stats_counts_embedded_and_collapsed():
    history: list[ChatTurn] = [
        {"role": "user", "content": "old [sent an image]"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "new"},
                {"type": "image_url", "image_url": {"url": "https://cdn.example/a.png"}},
            ],
        },
    ]

    stats = _context_stats(history, lambda url: 2048)

    assert stats.embedded == 1
    assert stats.collapsed == 1
    assert stats.cached_bytes == 2048
    assert stats.uncached == 0
    assert stats.text_chars == len("old [sent an image]") + len("new")


def test_format_context_preview_handles_empty_history():
    assert _format_context_preview([]) == "The context is empty."


def test_chatbot_cog_responds_to_own_name_without_mention():
    bot, cog = _build_cog()
    bot.user.name = "huahua"
    bot.user.display_name = "huahua"

    message = _make_message(9200, "huahua are you there")
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    assert cog._should_respond(message, state) is True


def test_chatbot_cog_own_name_is_case_insensitive():
    bot, cog = _build_cog()
    bot.user.name = "huahua"
    bot.user.display_name = "huahua"

    message = _make_message(9201, "Huahua what's up")
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    assert cog._should_respond(message, state) is True


def test_chatbot_cog_guild_nickname_wakes_the_bot():
    bot, cog = _build_cog()
    bot.user.name = "botuser"
    bot.user.display_name = "botuser"

    message = _make_message(9202, "huahua you around")
    message.guild.me.display_name = "Huahua"
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    assert cog._should_respond(message, state) is True


def test_chatbot_cog_wake_name_requires_a_whole_word():
    bot, cog = _build_cog()
    bot.user.name = "huahua"
    bot.user.display_name = "huahua"

    message = _make_message(9203, "huahuas are cool")
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with patch("nameless.command.chatbot.cog.random.random", return_value=1.0):
        assert cog._should_respond(message, state) is False


def test_chatbot_cog_configured_trigger_still_rolls():
    bot, cog = _build_cog()
    bot.user.name = "huahua"
    bot.user.display_name = "huahua"

    message = _make_message(9204, "nameless hello")
    state = GuildChatbotState(
        guild_id=123,
        channel_id=555,
        is_enabled=True,
        trigger_names=["nameless"],
    )

    with patch("nameless.command.chatbot.cog.random.random", return_value=0.5):
        assert cog._should_respond(message, state) is True

    with patch("nameless.command.chatbot.cog.random.random", return_value=0.9):
        assert cog._should_respond(message, state) is False


def test_chime_chance_sums_matched_words():
    cog = _build_chime_cog(base=0.2, cap=0.8)
    state = GuildChatbotState(
        guild_id=123,
        channel_id=555,
        is_enabled=True,
        chime_words={"what": 5, "huh": 8},
    )

    assert cog._chime_chance("what huh", state) == pytest.approx(0.33)
    assert cog._chime_chance("what is this", state) == pytest.approx(0.25)
    assert cog._chime_chance("something else", state) == pytest.approx(0.2)


def test_chime_chance_is_capped_by_config():
    cog = _build_chime_cog(base=0.2, cap=0.8)
    sixty = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 60})
    hundred = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 100})

    assert cog._chime_chance("what", sixty) == pytest.approx(0.8)
    assert cog._chime_chance("what", hundred) == pytest.approx(0.8)


def test_chime_chance_never_suppresses_the_base():
    cog = _build_chime_cog(base=0.9, cap=0.8)
    state = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 10})

    assert cog._chime_chance("what", state) == pytest.approx(0.9)


def test_chime_word_matches_whole_words_only():
    cog = _build_chime_cog(base=0.2, cap=0.8)
    state = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 100})

    assert cog._chime_chance("somewhat confused", state) == pytest.approx(0.2)


def test_chime_word_still_respects_cooldown():
    cog = _build_chime_cog(base=0.2, cap=0.8)
    state = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 100})
    message = _make_message(9300, "what is this")
    cog._last_unsolicited_reply[555] = 1000.0

    with patch("nameless.command.chatbot.cog.time.monotonic", return_value=1010.0):
        assert cog._should_respond(message, state) is False


def test_chime_word_raises_the_ambient_decision():
    cog = _build_chime_cog(base=0.2, cap=0.8)
    state = GuildChatbotState(guild_id=123, channel_id=555, chime_words={"what": 40})
    message = _make_message(9301, "what is this")

    with (
        patch("nameless.command.chatbot.cog.time.monotonic", return_value=10_000.0),
        patch("nameless.command.chatbot.cog.random.random", return_value=0.5),
    ):
        assert cog._should_respond(message, state) is True

    with (
        patch("nameless.command.chatbot.cog.time.monotonic", return_value=10_000.0),
        patch("nameless.command.chatbot.cog.random.random", return_value=0.7),
    ):
        assert cog._should_respond(message, state) is False


@pytest.mark.asyncio
async def test_chatbot_cog_sends_the_interim_line_before_the_final_reply():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(9400, "<@1000> whats the latest version", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    reply = ChatbotReply(text="it's 2.6.3", interim="checking real quick.")

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=reply),
        patch.object(cog, "_send_chunked_reply", new_callable=AsyncMock, return_value=9999) as mock_send,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.send.assert_awaited_once_with("checking real quick.")
    assert mock_send.await_args is not None


@pytest.mark.asyncio
async def test_chatbot_cog_sends_nothing_without_an_interim_line():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(9401, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    reply = ChatbotReply(text="hey", interim=None)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=reply),
        patch.object(cog, "_send_chunked_reply", new_callable=AsyncMock, return_value=9999),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_interim_is_suppressed_when_the_master_switch_is_off():
    bot = MagicMock()
    bot.config = NamelessConfig(chatbot=NamelessChatbotConfig(tools=NamelessChatbotToolsConfig(announce_tools=False)))
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user
    cog = ChatbotCog(bot)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9402, "<@1000> hi", mentions=[bot_user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    reply = ChatbotReply(text="hey", interim="should not show")

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=reply),
        patch.object(cog, "_send_chunked_reply", new_callable=AsyncMock, return_value=9999),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)

    message.channel.send.assert_not_awaited()
