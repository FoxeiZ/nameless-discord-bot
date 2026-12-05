from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest
from nameless.command.chatbot.buffer import ChannelChatBuffer
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.chatbot.models import CachedMessage, ChatTurn, GuildChatbotState
from nameless.command.chatbot.service import ChatbotService
from nameless.config import NamelessChatbotApiConfig, NamelessChatbotConfig, NamelessConfig


def _make_mock_message(
    *,
    content: str,
    channel_id: int = 100,
    author_id: int = 200,
    author_name: str = "TestUser",
    is_bot: bool = False,
    message_id: int = 300,
    reference: discord.MessageReference | None = None,
) -> MagicMock:
    msg = MagicMock(spec=discord.Message)
    msg.id = message_id
    msg.clean_content = content
    msg.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = channel_id
    msg.channel.typing = MagicMock()
    msg.channel.send = AsyncMock()
    msg.reply = AsyncMock()
    msg.author = MagicMock(spec=discord.Member)
    msg.author.id = author_id
    msg.author.display_name = author_name
    msg.author.bot = is_bot
    msg.guild = MagicMock(spec=discord.Guild)
    msg.guild.id = 500
    msg.mentions = []
    msg.reference = reference
    msg.attachments = []
    return msg


def test_buffer_message_capacity_and_eviction() -> None:
    buffer = ChannelChatBuffer(max_messages=3, prefixes=["!"])
    assert buffer.max_messages == 3

    for i in range(5):
        msg = _make_mock_message(content=f"message {i}", message_id=1000 + i)
        cached = buffer.add_message(msg)
        assert cached is not None
        assert isinstance(cached, CachedMessage)

    history = buffer.get_chat_messages(100)
    lines: list[str] = []
    for turn in history:
        content = turn["content"]
        assert isinstance(content, str)
        lines.extend(content.splitlines())
    assert len(lines) == 3
    assert "message 2" in lines[0]
    assert "message 3" in lines[1]
    assert "message 4" in lines[2]
    assert "message 0" not in "\n".join(lines)
    assert "message 1" not in "\n".join(lines)


def test_buffer_command_message_filtering() -> None:
    buffer = ChannelChatBuffer(max_messages=10, prefixes=["nl."])
    cmd_msg = _make_mock_message(content="nl.play some song")
    assert buffer.add_message(cmd_msg) is None

    slash_msg = _make_mock_message(content="/help")
    assert buffer.add_message(slash_msg) is None

    empty_msg = _make_mock_message(content="   ")
    assert buffer.add_message(empty_msg) is None


def test_buffer_clear() -> None:
    buffer = ChannelChatBuffer(max_messages=5)
    msg = _make_mock_message(content="hello")
    buffer.add_message(msg)
    assert buffer.get_chat_messages(100) != []
    buffer.clear(100)
    assert buffer.get_chat_messages(100) == []


@pytest.mark.asyncio
async def test_chatbot_service_generate_response_mock() -> None:
    config = NamelessChatbotConfig(
        api=NamelessChatbotApiConfig(
            base_url="https://fake-endpoint.local/v1",
            api_key="secret",
            model="test-model",
        ),
        system_prompt="You are {bot_name}.",
    )
    service = ChatbotService(config=config)

    # empty history returns None immediately
    empty_result = await service.generate_response([], "Nameless")
    assert empty_result is None

    mock_choice = MagicMock()
    mock_choice.message.content = "Hello there!"
    mock_completion = MagicMock()
    mock_completion.choices = [mock_choice]

    history: list[ChatTurn] = [{"role": "user", "content": "User: Hi"}]

    with patch.object(service.client.chat.completions, "create", new_callable=AsyncMock) as mock_create:
        mock_create.return_value = mock_completion
        result = await service.generate_response(history, "Nameless")
        assert result is not None
        assert result.text == "Hello there!"
        mock_create.assert_awaited_once()

        # silence tokens return None
        mock_choice.message.content = "[SILENT] No comment"
        silent_result = await service.generate_response(history, "Nameless")
        assert silent_result is None

        mock_choice.message.content = "[PASS]"
        pass_result = await service.generate_response(history, "Nameless")
        assert pass_result is None


@pytest.mark.asyncio
async def test_chatbot_service_suppresses_repeated_reply() -> None:
    config = NamelessChatbotConfig(
        api=NamelessChatbotApiConfig(
            base_url="https://fake-endpoint.local/v1",
            api_key="secret",
            model="test-model",
        ),
        system_prompt="You are {bot_name}.",
    )
    service = ChatbotService(config=config)

    history: list[ChatTurn] = [
        {"role": "user", "content": "Alice: can you see the gif"},
        {"role": "assistant", "content": "yeah i can read the link, it's just text to me"},
        {"role": "user", "content": "Alice: really"},
    ]

    repeated = MagicMock()
    repeated.choices = [MagicMock()]
    repeated.choices[0].message.content = "yeah i can read the link, it's just text to me tho"

    with patch.object(
        service.client.chat.completions, "create", new_callable=AsyncMock, return_value=repeated
    ) as mock_create:
        result = await service.generate_response(history, "Nameless")
        # repeats on both the first try and the nudge retry, so nothing is sent
        assert result is None
        assert mock_create.await_count == 2


@pytest.mark.asyncio
async def test_chatbot_service_client_lifecycle() -> None:
    service = ChatbotService(config=NamelessChatbotConfig())
    with patch.object(service.client, "close", new_callable=AsyncMock) as mock_close:
        await service.close()
        mock_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_chatbot_cog_unload_closes_client() -> None:
    mock_bot = MagicMock()
    mock_bot.config = NamelessConfig()

    cog = ChatbotCog(mock_bot)
    with patch.object(cog.service.client, "close", new_callable=AsyncMock) as mock_close:
        await cog.cog_unload()
        mock_close.assert_awaited_once()


def test_chatbot_cog_should_respond() -> None:
    mock_bot = MagicMock()
    mock_bot.config = NamelessConfig()
    mock_bot.user = MagicMock(spec=discord.ClientUser)
    mock_bot.user.id = 9999
    mock_bot.user.display_name = "NamelessBot"

    cog = ChatbotCog(mock_bot)
    state = GuildChatbotState(
        guild_id=500,
        channel_id=100,
        trigger_names=["nameless", "botty"],
        is_enabled=True,
    )

    # 1. mention response
    msg = _make_mock_message(content="hey")
    msg.mentions = [mock_bot.user]
    assert cog._should_respond(msg, state) is True

    # 2. bot reply response
    ref = MagicMock()
    ref.resolved = MagicMock(spec=discord.Message)
    ref.resolved.author.id = mock_bot.user.id
    reply_msg = _make_mock_message(content="replying to bot", reference=ref)
    assert cog._should_respond(reply_msg, state) is True
