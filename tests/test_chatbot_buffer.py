from datetime import UTC, datetime
from unittest.mock import MagicMock

import discord
from nameless.command.chatbot.buffer import ChannelChatBuffer


def make_mock_message(
    content: str,
    channel_id: int = 100,
    author_id: int = 200,
    author_name: str = "Alice",
    message_id: int = 1,
    is_bot: bool = False,
    reply_to: str | None = None,
) -> discord.Message:
    msg = MagicMock(spec=discord.Message)
    msg.id = message_id
    msg.clean_content = content
    msg.channel = MagicMock(spec=discord.TextChannel)
    msg.channel.id = channel_id
    msg.author = MagicMock(spec=discord.Member)
    msg.author.id = author_id
    msg.author.display_name = author_name
    msg.author.bot = is_bot
    msg.created_at = datetime.now(UTC)

    if reply_to:
        ref = MagicMock()
        resolved_msg = MagicMock(spec=discord.Message)
        resolved_msg.author = MagicMock(spec=discord.Member)
        resolved_msg.author.display_name = reply_to
        ref.resolved = resolved_msg
        msg.reference = ref
    else:
        msg.reference = None

    return msg


def test_command_detection():
    buf = ChannelChatBuffer(max_length=5)
    assert buf.is_command_message("?play music") is True
    assert buf.is_command_message("/chatbot status") is True
    assert buf.is_command_message("!skip") is True
    assert buf.is_command_message("nl.help") is True
    assert buf.is_command_message("hello everyone") is False
    assert buf.is_command_message("why does python do this?") is False


def test_buffer_add_and_format():
    buf = ChannelChatBuffer(max_length=3)
    msg1 = make_mock_message("hey what is up", channel_id=10, author_name="Alice", message_id=1)
    msg2 = make_mock_message("not much, you?", channel_id=10, author_name="Bob", message_id=2, reply_to="Alice")

    buf.add_message(msg1)
    buf.add_message(msg2)

    history = buf.get_formatted_history(10)
    assert "Alice: hey what is up" in history
    assert "Bob (replying to Alice): not much, you?" in history


def test_buffer_sliding_window():
    buf = ChannelChatBuffer(max_length=2)
    m1 = make_mock_message("msg 1", channel_id=10, author_name="A", message_id=1)
    m2 = make_mock_message("msg 2", channel_id=10, author_name="B", message_id=2)
    m3 = make_mock_message("msg 3", channel_id=10, author_name="C", message_id=3)

    buf.add_message(m1)
    buf.add_message(m2)
    buf.add_message(m3)

    history = buf.get_formatted_history(10)
    assert "msg 1" not in history
    assert "msg 2" in history
    assert "msg 3" in history


def test_command_skipped_from_buffer():
    buf = ChannelChatBuffer(max_length=5)
    m1 = make_mock_message("normal text", channel_id=10)
    cmd = make_mock_message("?play song", channel_id=10)

    res1 = buf.add_message(m1)
    res2 = buf.add_message(cmd)

    assert res1 is not None
    assert res2 is None
    assert "?play song" not in buf.get_formatted_history(10)
