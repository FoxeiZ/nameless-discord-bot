from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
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
    NamelessChatbotVisionConfig,
    NamelessConfig,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from discord.http import Route
    from discord.types.gateway import MessageUpdateEvent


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
    monkeypatch.setattr(ChatbotCog, "_update_persisted_attachments", _noop)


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


def _allowed_bot_cog(allowed: list[int]) -> tuple[MagicMock, ChatbotCog]:
    bot = MagicMock()
    bot.config = NamelessConfig(chatbot=NamelessChatbotConfig(allowed_bot_ids=allowed))
    bot.config.chatbot.pacing.reply_debounce_seconds = 0.0
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user
    return bot, ChatbotCog(bot)


@pytest.mark.asyncio
async def test_chatbot_cog_answers_an_allowed_bot():
    bot, cog = _allowed_bot_cog([4000])
    message = _make_message(9700, "<@1000> hello from a bot", mentions=[bot.user])
    message.author.bot = True
    message.author.id = 4000
    message.author.display_name = "Friend Bot"
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi bot")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_awaited_once_with("hi bot")
    history = _sent_history(mock_gen)
    assert history[-1]["role"] == "user"
    assert "Friend Bot" in str(history[-1]["content"])


@pytest.mark.asyncio
async def test_chatbot_cog_allowed_bot_skips_the_opt_in_gate():
    """A bot named in the allowlist is an admin decision, not a member choice."""
    bot, cog = _allowed_bot_cog([4000])
    message = _make_message(9710, "<@1000> hi", mentions=[bot.user])
    message.author.bot = True
    message.author.id = 4000
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hey")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_awaited_once_with("hey")


@pytest.mark.asyncio
async def test_chatbot_cog_ignores_a_bot_not_in_the_allowlist():
    bot, cog = _allowed_bot_cog([4000])
    message = _make_message(9720, "<@1000> hi", mentions=[bot.user])
    message.author.bot = True
    message.author.id = 4001

    with patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock) as mock_state:
        await cog.on_message(message)
        mock_state.assert_not_called()


@pytest.mark.asyncio
async def test_a_url_only_message_schedules_a_late_embed_refresh():
    _bot, cog = _build_cog()
    message = _make_message(9800, "https://example.invalid/gif")

    cog._schedule_embed_refresh(message)
    tasks = list(cog._embed_refresh_tasks.values())

    assert 9800 in cog._embed_refresh_tasks
    cog._cancel_embed_refreshes()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_plain_text_and_attachments_do_not_schedule_a_refresh():
    _bot, cog = _build_cog()

    cog._schedule_embed_refresh(_make_message(9801, "just talking"))
    cog._schedule_embed_refresh(_make_message(9802, "look", image_url="https://cdn.example/x.png"))

    assert cog._embed_refresh_tasks == {}


@pytest.mark.asyncio
async def test_a_late_link_preview_is_added_to_the_buffered_line():
    _bot, cog = _build_cog()
    message = _make_message(9810, "https://example.invalid/gif")
    cog.buffer.add_message(message)

    refreshed = _make_message(9810, "https://example.invalid/gif", image_url="https://cdn.example/x.webp")
    message.channel.fetch_message = AsyncMock(return_value=refreshed)

    with patch("asyncio.sleep", new_callable=AsyncMock):
        await cog._refresh_embed_later(message)

    assert _image_urls_in(cog.buffer.get_chat_messages(555)) == ["https://cdn.example/x.webp"]


@pytest.mark.asyncio
async def test_a_late_link_preview_is_picked_up_from_the_update_event():
    """The update event carries the embeds, so no refetch is needed."""
    _bot, cog = _build_cog()
    message = _make_message(9820, "https://example.invalid/gif")
    cog.buffer.add_message(message)

    updated = _make_message(9820, "https://example.invalid/gif")
    updated.embeds = [_gifv_embed("https://cdn.example/x.webp", "https://cdn.example/x.mp4")]

    with patch.object(cog, "_update_persisted_attachments", new_callable=AsyncMock) as mock_persist:
        await cog.on_raw_message_edit(_update_event(updated))

    assert _image_urls_in(cog.buffer.get_chat_messages(555)) == [
        "https://cdn.example/x.webp",
        "https://cdn.example/x.mp4",
    ]
    mock_persist.assert_awaited_once_with(9820, ["https://cdn.example/x.webp", "https://cdn.example/x.mp4"])


@pytest.mark.asyncio
async def test_an_edit_to_an_unbuffered_message_is_ignored():
    _bot, cog = _build_cog()
    updated = _make_message(9821, "https://example.invalid/gif")
    updated.embeds = [_gifv_embed("https://cdn.example/x.webp")]

    with patch.object(cog, "_update_persisted_attachments", new_callable=AsyncMock) as mock_persist:
        await cog.on_raw_message_edit(_update_event(updated))

    mock_persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_edit_without_images_is_ignored():
    _bot, cog = _build_cog()
    message = _make_message(9822, "https://example.invalid/gif")
    cog.buffer.add_message(message)

    edited = _make_message(9822, "https://example.invalid/gif (edited)")

    with patch.object(cog, "_update_persisted_attachments", new_callable=AsyncMock) as mock_persist:
        await cog.on_raw_message_edit(_update_event(edited))

    mock_persist.assert_not_awaited()
    assert _image_urls_in(cog.buffer.get_chat_messages(555)) == []


@pytest.mark.asyncio
async def test_an_update_event_is_ignored_when_vision_is_off():
    bot = MagicMock()
    bot.config = NamelessConfig(chatbot=NamelessChatbotConfig(vision=NamelessChatbotVisionConfig(vision=False)))
    cog = ChatbotCog(bot)
    cog.buffer.add_message(_make_message(9823, "https://example.invalid/gif"))

    updated = _make_message(9823, "https://example.invalid/gif")
    updated.embeds = [_gifv_embed("https://cdn.example/x.webp")]

    with patch.object(cog, "_update_persisted_attachments", new_callable=AsyncMock) as mock_persist:
        await cog.on_raw_message_edit(_update_event(updated))

    mock_persist.assert_not_awaited()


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
    cog.config.chatbot.pacing.reply_debounce_seconds = 0.0
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.created_at = datetime.now(UTC)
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
        patch.object(
            cog.service,
            "generate_response",
            new_callable=AsyncMock,
            return_value=ChatbotReply(text="hey! how is it going?"),
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    # a quiet channel gets a plain send; quoting is only for crowded channels
    message.channel.send.assert_awaited_once_with("hey! how is it going?")
    message.reply.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_followup_responds():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user

    cog = ChatbotCog(bot)
    cog.config.chatbot.pacing.reply_debounce_seconds = 0.0
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    # follow-up message without mention or trigger name
    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.created_at = datetime.now(UTC)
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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="just chilling")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_awaited_once_with("just chilling")
    assert 555 in cog._active_sessions
    assert cog._active_sessions[555][0] == 2000


@pytest.mark.asyncio
async def test_chatbot_cog_active_session_survives_another_user():
    """Another author speaking must not end the active conversation.

    Deliberate reversal of the earlier behaviour: in a busy channel someone else can
    chat while the bot is still in a conversation with the session owner. The session
    now ends only on timeout, on reset, or when its owner addresses another human.
    """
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
        # the other user's message does not auto-trigger a reply, but the session holds
        assert cog._should_respond(message, state) is False
        assert 555 in cog._active_sessions
        assert cog._active_sessions[555][0] == 2000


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
    cog.config.chatbot.pacing.reply_debounce_seconds = 0.0
    cog._active_sessions[555] = (2000, 100000.0)
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.created_at = datetime.now(UTC)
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
        await _drain_reply(cog)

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

    async def slow_generate(
        history: list[ChatTurn],
        bot_name: str,
        on_interim: object = None,
        *args: object,
        **kwargs: object,
    ) -> ChatbotReply:
        clock["now"] = 1100.0
        return ChatbotReply(text="hey")

    with (
        patch("nameless.command.chatbot.cog.time.monotonic", side_effect=lambda: clock["now"]),
        patch.object(cog.service, "generate_response", side_effect=slow_generate),
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9101),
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
    message.created_at = datetime.now(UTC)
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
    cog.config.chatbot.pacing.reply_debounce_seconds = 0.0
    cog._user_privacy_cache[2000] = True

    message = MagicMock(spec=discord.Message)
    message.author.bot = False
    message.author.id = 2000
    message.guild = MagicMock()
    message.guild.id = 123
    message.channel.id = 555
    message.created_at = datetime.now(UTC)
    message.clean_content = "<@1000> hello"
    message.mentions = [bot_user]
    message.reference = None
    message.reply = AsyncMock()
    message.channel.send = AsyncMock()

    typing_ctx = MagicMock()
    typing_ctx.__aenter__ = AsyncMock(return_value=None)
    typing_ctx.__aexit__ = AsyncMock(return_value=None)
    message.channel.typing.return_value = typing_ctx

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True, require_opt_in=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hello!")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_awaited_once_with("hello!")


def _build_cog() -> tuple[MagicMock, ChatbotCog]:
    bot = MagicMock()
    bot.config = NamelessConfig()
    # the debounce itself is covered by its own tests; these ones want the reply now
    bot.config.chatbot.pacing.reply_debounce_seconds = 0.0
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.id = 1000
    bot_user.display_name = "Nameless"
    bot.user = bot_user
    cog = ChatbotCog(bot)
    return bot, cog


async def _drain_reply(cog: ChatbotCog, channel_id: int = 555) -> None:
    """Join the pending debounce worker so the reply has really been sent."""
    worker = cog._reply_workers.get(channel_id)
    if worker is None:
        return
    await asyncio.wait_for(worker, timeout=5)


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
    message.channel = MagicMock(spec=discord.TextChannel)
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


def _update_event(message: MagicMock) -> discord.RawMessageUpdateEvent:
    return discord.RawMessageUpdateEvent(cast("MessageUpdateEvent", {}), message)


def _gifv_embed(thumbnail_url: str, video_url: str | None = None) -> discord.Embed:
    payload: dict[str, object] = {"type": "gifv", "thumbnail": {"url": thumbnail_url}}
    if video_url is not None:
        payload["video"] = {"url": video_url}
    return discord.Embed.from_dict(payload)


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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="nice pic")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="i see it")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.fetch_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_refetches_a_buffered_line_that_never_got_its_image():
    """A preview that never arrived must not disable the reference recovery path.

    The referenced line is buffered but has no image urls, because the update event and
    the backstop refetch both missed it. Replying to it must still fetch the message and
    fill the line in, rather than skipping it for being buffered.
    """
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True
    cog.buffer.add_message(_make_message(42, "https://example.invalid/gif"))

    message = _make_message(7004, "<@1000> what was that", mentions=[bot.user])
    message.reference = _reference(42)
    fetched = _make_message(42, "https://example.invalid/gif", image_url="https://cdn.example/x.webp")
    message.channel.fetch_message = AsyncMock(return_value=fetched)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="the gif")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

        message.channel.fetch_message.assert_awaited_once_with(42)
        history = _sent_history(mock_gen)

    assert _image_urls_in(history) == ["https://cdn.example/x.webp"]


@pytest.mark.asyncio
async def test_a_recovered_reference_image_is_persisted_and_not_duplicated():
    """The fetched image is stored on the line and the line appears once in history."""
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True
    cog.buffer.add_message(_make_message(42, "https://example.invalid/gif"))

    message = _make_message(7005, "<@1000> what was that", mentions=[bot.user])
    message.reference = _reference(42)
    fetched = _make_message(42, "https://example.invalid/gif", image_url="https://cdn.example/x.webp")
    message.channel.fetch_message = AsyncMock(return_value=fetched)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="the gif")
        ) as mock_gen,
        patch.object(cog, "_update_persisted_attachments", new_callable=AsyncMock) as mock_persist,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

        history = _sent_history(mock_gen)
        mock_persist.assert_awaited_once_with(42, ["https://cdn.example/x.webp"])

    assert sum(1 for turn in history if "example.invalid/gif" in repr(turn["content"])) == 1
    assert _image_urls_in(history) == ["https://cdn.example/x.webp"]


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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="ok")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="ok")
        ) as mock_gen,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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

    async def slow_generate(
        history: list[ChatTurn],
        bot_name: str,
        on_interim: object = None,
        *args: object,
        **kwargs: object,
    ) -> ChatbotReply:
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
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9000),
        patch("asyncio.sleep", side_effect=fast_sleep),
    ):
        first = asyncio.create_task(cog.on_message(first_message))
        await asyncio.wait_for(started.wait(), timeout=2)

        second = asyncio.create_task(cog.on_message(second_message))
        await real_sleep(0.05)

        # the second message joins the pending batch, so only one generation is in flight
        assert mock_gen.await_count == 1

        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=2)
        await asyncio.wait_for(cog._reply_workers[555], timeout=2)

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
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9999) as mock_send,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9999),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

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
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9999),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_debounces_a_burst_into_one_reply():
    bot, cog = _build_cog()
    cog.config.chatbot.pacing.reply_debounce_seconds = 0.05
    cog._user_privacy_cache[2000] = True

    messages = [_make_message(6000 + index, "<@1000> hi", mentions=[bot.user]) for index in range(3)]
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock) as mock_respond,
    ):
        for message in messages:
            await cog.on_message(message)
        await _drain_reply(cog)

    mock_respond.assert_awaited_once()
    assert mock_respond.await_args is not None
    assert mock_respond.await_args.args[0] is messages[-1]


@pytest.mark.asyncio
async def test_chatbot_cog_gives_one_follow_up_batch_for_messages_during_generation():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    first = _make_message(6100, "<@1000> first", mentions=[bot.user])
    second = _make_message(6101, "<@1000> second", mentions=[bot.user])
    third = _make_message(6102, "<@1000> third", mentions=[bot.user])

    started = asyncio.Event()
    release = asyncio.Event()
    handled: list[discord.Message] = []

    async def slow_respond(message: discord.Message, guild_id: int) -> None:
        handled.append(message)
        started.set()
        await release.wait()

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", side_effect=slow_respond),
    ):
        await cog.on_message(first)
        await asyncio.wait_for(started.wait(), timeout=2)

        await cog.on_message(second)
        await cog.on_message(third)
        # both late messages share the one pending worker instead of adding another
        assert len(cog._reply_workers) == 1

        release.set()
        await asyncio.wait_for(cog._reply_workers[555], timeout=2)

    assert handled == [first, third]


@pytest.mark.asyncio
async def test_chatbot_cog_worker_survives_a_failed_reply():
    """A failed generation must not orphan a queued follow-up batch."""
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    first = _make_message(6110, "<@1000> first", mentions=[bot.user])
    second = _make_message(6111, "<@1000> second", mentions=[bot.user])

    started = asyncio.Event()
    release = asyncio.Event()
    handled: list[discord.Message] = []

    async def flaky_respond(message: discord.Message, guild_id: int) -> None:
        handled.append(message)
        if len(handled) == 1:
            started.set()
            await release.wait()
            raise RuntimeError("send failed")

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", side_effect=flaky_respond),
    ):
        await cog.on_message(first)
        await asyncio.wait_for(started.wait(), timeout=2)

        await cog.on_message(second)
        release.set()
        await asyncio.wait_for(cog._reply_workers[555], timeout=2)

    assert handled == [first, second]


@pytest.mark.asyncio
async def test_chatbot_cog_unload_cancels_a_pending_reply():
    bot, cog = _build_cog()
    cog.config.chatbot.pacing.reply_debounce_seconds = 30.0
    cog._user_privacy_cache[2000] = True

    message = _make_message(6200, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock) as mock_respond,
    ):
        await cog.on_message(message)
        worker = cog._reply_workers[555]
        await cog.cog_unload()

    assert 555 not in cog._pending_replies
    assert 555 not in cog._reply_workers
    assert worker.cancelled()
    mock_respond.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_cancel_pending_reply_stops_the_worker():
    bot, cog = _build_cog()
    cog.config.chatbot.pacing.reply_debounce_seconds = 30.0
    cog._user_privacy_cache[2000] = True

    message = _make_message(6300, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        worker = cog._reply_workers[555]
        cog._cancel_pending_reply(555)

    assert 555 not in cog._pending_replies
    assert 555 not in cog._reply_workers
    with pytest.raises(asyncio.CancelledError):
        await worker


def _add_crowding_line(cog: ChatbotCog, author_id: int, message_id: int) -> MagicMock:
    """Buffer one line from another human so the channel counts as crowded."""
    line = _make_message(message_id, "unrelated chatter")
    line.author.id = author_id
    line.author.display_name = "Bob"
    cog.buffer.add_message(line)
    return line


@pytest.mark.asyncio
async def test_chatbot_cog_quotes_a_direct_address_in_a_crowded_channel():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True
    _add_crowding_line(cog, author_id=3000, message_id=6400)

    message = _make_message(6401, "<@1000> hey", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi friend")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    # a quote anchors the answer without a second notification
    message.reply.assert_awaited_once_with("hi friend", mention_author=False)
    message.channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_chatbot_cog_pings_when_the_config_asks_for_it():
    bot, cog = _build_cog()
    cog.config.chatbot.pacing.ping_when_crowded = True
    cog._user_privacy_cache[2000] = True
    _add_crowding_line(cog, author_id=3000, message_id=6410)

    message = _make_message(6411, "<@1000> hey", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi friend")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.reply.assert_awaited_once_with("hi friend", mention_author=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("ping_when_crowded", "expected_ping"), [(False, False), (True, True)])
async def test_chatbot_cog_chime_targets_the_session_owner(
    ping_when_crowded: bool,
    expected_ping: bool,
):
    _bot, cog = _build_cog()
    cog.config.chatbot.chime.chime_in_chance = 1.0
    cog.config.chatbot.pacing.ping_when_crowded = ping_when_crowded
    cog._user_privacy_cache[2000] = True
    cog._user_privacy_cache[3000] = True

    alice_line = _make_message(6420, "my latest thought")
    cog.buffer.add_message(alice_line)
    cog._active_sessions[555] = (2000, time.monotonic())

    bob = _make_message(6421, "unrelated thing")
    bob.author.id = 3000
    bob.author.display_name = "Bob"
    fetched = MagicMock(spec=discord.Message)
    fetched.id = 6420
    fetched.channel = bob.channel
    fetched.reply = AsyncMock(return_value=MagicMock(id=9999))
    bob.channel.fetch_message = AsyncMock(return_value=fetched)

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hey")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(bob)
        await _drain_reply(cog)

    bob.channel.fetch_message.assert_awaited_once_with(6420)
    fetched.reply.assert_awaited_once_with("hey", mention_author=expected_ping)
    bob.reply.assert_not_awaited()
    # the other author joining did not steal the conversation
    assert cog._active_sessions[555][0] == 2000


@pytest.mark.asyncio
async def test_chatbot_cog_falls_back_to_the_trigger_when_the_target_is_gone():
    _bot, cog = _build_cog()
    cog.config.chatbot.chime.chime_in_chance = 1.0
    cog._user_privacy_cache[2000] = True
    cog._user_privacy_cache[3000] = True

    cog.buffer.add_message(_make_message(6430, "my latest thought"))
    cog._active_sessions[555] = (2000, time.monotonic())

    bob = _make_message(6431, "unrelated thing")
    bob.author.id = 3000
    bob.channel.fetch_message = AsyncMock(side_effect=discord.NotFound(MagicMock(), "Unknown Message"))

    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hey")),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(bob)
        await _drain_reply(cog)

    bob.reply.assert_awaited_once_with("hey", mention_author=False)


def test_chatbot_cog_chime_does_not_cooldown_when_monotonic_clock_is_low():
    """Fresh VMs can have time.monotonic() < cooldown_seconds; first chime must still fire."""
    _bot, cog = _build_cog()
    cog.config.chatbot.chime.chime_in_chance = 1.0
    cog.config.chatbot.chime.cooldown_seconds = 45
    cog._user_privacy_cache[2000] = True
    message = _make_message(6435, "anyone around?")
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with patch("nameless.command.chatbot.cog.time.monotonic", return_value=10.0):
        assert cog._should_respond(message, state) is True


@pytest.mark.asyncio
async def test_chatbot_cog_falls_back_to_a_plain_send_when_the_trigger_is_gone():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True
    _add_crowding_line(cog, author_id=3000, message_id=6440)

    message = _make_message(6441, "<@1000> hey", mentions=[bot.user])
    message.reply = AsyncMock(side_effect=discord.NotFound(MagicMock(), "Unknown Message"))
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(
            cog.service, "generate_response", new_callable=AsyncMock, return_value=ChatbotReply(text="hi friend")
        ),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    message.channel.send.assert_awaited_once_with("hi friend")


@pytest.mark.asyncio
async def test_chatbot_cog_sends_each_burst_part_as_its_own_message():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(6450, "<@1000> tell me", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    reply = ChatbotReply(text="one\ntwo\nthree", parts=("one", "two", "three"))

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", new_callable=AsyncMock, return_value=reply),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    assert [call.args[0] for call in message.channel.send.await_args_list] == ["one", "two", "three"]
    message.reply.assert_not_awaited()


def _configure_typing(
    cog: ChatbotCog,
    *,
    debounce: float = 4.0,
    extend: float = 8.0,
    multiplier: float = 3.0,
    max_wait: float = 30.0,
) -> None:
    pacing = cog.config.chatbot.pacing
    pacing.reply_debounce_seconds = debounce
    pacing.typing_extend_seconds = extend
    pacing.typing_wait_multiplier = multiplier
    pacing.typing_max_wait_seconds = max_wait


async def _stop_worker(cog: ChatbotCog, channel_id: int = 555) -> None:
    """Cancel a queued reply worker and wait for the cancellation to land."""
    worker = cog._reply_workers.get(channel_id)
    cog._pending_replies.pop(channel_id, None)
    if worker is None:
        return
    if not worker.done():
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker


@pytest.mark.asyncio
async def test_typing_extends_a_pending_reply():
    bot, cog = _build_cog()
    _configure_typing(cog)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9600, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        pending = cog._pending_replies[555]
        before = pending.deadline

        await cog.on_typing(message.channel, message.author, datetime.now(UTC))

        assert pending.deadline > before
        assert pending.deadline <= pending.expires_at
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_another_author_typing_does_not_hold_the_reply():
    bot, cog = _build_cog()
    _configure_typing(cog)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9610, "<@1000> hi", mentions=[bot.user])
    other = _make_message(9611, "unrelated")
    other.author.id = 3000
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        pending = cog._pending_replies[555]
        before = pending.deadline

        await cog.on_typing(message.channel, other.author, datetime.now(UTC))

        assert pending.deadline == before
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_the_bot_typing_does_not_hold_the_reply():
    bot, cog = _build_cog()
    _configure_typing(cog)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9620, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        pending = cog._pending_replies[555]
        before = pending.deadline

        await cog.on_typing(message.channel, bot.user, datetime.now(UTC))

        assert pending.deadline == before
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_typing_without_a_queued_reply_does_nothing():
    _bot, cog = _build_cog()
    _configure_typing(cog)

    message = _make_message(9630, "just chatting")

    await cog.on_typing(message.channel, message.author, datetime.now(UTC))

    assert 555 not in cog._pending_replies
    assert 555 not in cog._reply_workers


@pytest.mark.asyncio
async def test_typing_never_extends_past_the_burst_cap():
    bot, cog = _build_cog()
    _configure_typing(cog, extend=1000.0, multiplier=3.0, max_wait=30.0)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9640, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        pending = cog._pending_replies[555]

        for _ in range(3):
            await cog.on_typing(message.channel, message.author, datetime.now(UTC))

        assert pending.deadline == pending.expires_at
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_a_new_message_resets_the_extended_window():
    bot, cog = _build_cog()
    _configure_typing(cog)
    cog._user_privacy_cache[2000] = True

    first = _make_message(9650, "<@1000> one", mentions=[bot.user])
    second = _make_message(9651, "<@1000> two", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(first)
        await cog.on_typing(first.channel, first.author, datetime.now(UTC))

        await cog.on_message(second)
        pending = cog._pending_replies[555]
        now = time.monotonic()

        assert pending.message is second
        assert pending.deadline - now <= 4.2
        assert pending.expires_at - pending.deadline <= 8.2
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_typing_extension_can_be_disabled():
    bot, cog = _build_cog()
    _configure_typing(cog, extend=0.0)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9660, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        pending = cog._pending_replies[555]
        before = pending.deadline

        await cog.on_typing(message.channel, message.author, datetime.now(UTC))

        assert pending.deadline == before
        await _stop_worker(cog)


@pytest.mark.asyncio
async def test_a_typing_event_postpones_the_worker():
    bot, cog = _build_cog()
    _configure_typing(cog, debounce=0.1, extend=0.3)
    cog._user_privacy_cache[2000] = True

    message = _make_message(9670, "<@1000> hi", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)
    handled_at: list[float] = []

    async def record(message: discord.Message, guild_id: int) -> None:
        handled_at.append(time.monotonic())

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog, "_respond", side_effect=record),
    ):
        started = time.monotonic()
        await cog.on_message(message)
        await asyncio.sleep(0.05)
        await cog.on_typing(message.channel, message.author, datetime.now(UTC))
        await asyncio.wait_for(cog._reply_workers[555], timeout=5)

    assert handled_at
    assert handled_at[0] - started >= 0.3


@pytest.mark.asyncio
async def test_chatbot_cog_does_not_repeat_an_interim_the_service_already_sent():
    bot, cog = _build_cog()
    cog._user_privacy_cache[2000] = True

    message = _make_message(9500, "<@1000> whats the latest", mentions=[bot.user])
    state = GuildChatbotState(guild_id=123, channel_id=555, is_enabled=True)

    async def generate_with_announcement(
        history: list[ChatTurn],
        bot_name: str,
        on_interim: Callable[[str], Awaitable[None]] | None = None,
        *args: object,
        **kwargs: object,
    ) -> ChatbotReply:
        if on_interim is not None:
            await on_interim("checking early")
        return ChatbotReply(text="answer", interim="checking early")

    with (
        patch.object(cog, "_get_or_load_guild_state", new_callable=AsyncMock, return_value=state),
        patch.object(cog.service, "generate_response", side_effect=generate_with_announcement),
        patch.object(cog, "_send_reply", new_callable=AsyncMock, return_value=9999),
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        await cog.on_message(message)
        await _drain_reply(cog)

    # sent once, by the callback, while the service was working
    message.channel.send.assert_awaited_once_with("checking early")


@pytest.mark.asyncio
async def test_chatbot_cog_refreshes_attachment_url():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.http.request = AsyncMock(
        return_value={
            "refreshed_urls": [
                {
                    "original": "https://cdn.discordapp.com/attachments/1/2/pic.png?ex=old",
                    "refreshed": "https://cdn.discordapp.com/attachments/1/2/pic.png?ex=new",
                }
            ]
        }
    )
    cog = ChatbotCog(bot)

    res = await cog._refresh_attachment_url("https://cdn.discordapp.com/attachments/1/2/pic.png?ex=old")
    assert res == "https://cdn.discordapp.com/attachments/1/2/pic.png?ex=new"
    bot.http.request.assert_awaited_once()
    await_args = bot.http.request.await_args
    assert await_args is not None
    args: tuple[object, ...] = await_args.args
    route_arg = cast("Route", args[0])
    assert route_arg.method == "POST"
    assert route_arg.path == "/attachments/refresh-urls"
    kwargs = await_args.kwargs
    assert kwargs.get("json") == {"attachment_urls": ["https://cdn.discordapp.com/attachments/1/2/pic.png?ex=old"]}


@pytest.mark.asyncio
async def test_chatbot_cog_refresh_attachment_url_handles_error():
    bot = MagicMock()
    bot.config = NamelessConfig()
    bot.http.request = AsyncMock(side_effect=RuntimeError("discord network error"))
    cog = ChatbotCog(bot)

    res = await cog._refresh_attachment_url("https://cdn.discordapp.com/attachments/1/2/pic.png?ex=old")
    assert res is None
