from datetime import UTC, datetime
from unittest.mock import MagicMock

import discord
from nameless.command.chatbot.buffer import ChannelChatBuffer
from nameless.command.chatbot.models import CachedMessage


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

    history = buf.get_chat_messages(10)
    assert len(history) == 1
    assert history[0]["role"] == "user"
    assert "Alice: hey what is up" in history[0]["content"]
    assert "Bob (replying to Alice): not much, you?" in history[0]["content"]


def test_buffer_bot_message_becomes_assistant_turn():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("hello bot", channel_id=10, author_name="Alice"))
    buf.add_bot_message(10, "Nameless", "hey, what's up")

    history = buf.get_chat_messages(10)
    assert [turn["role"] for turn in history] == ["user", "assistant"]
    assert history[1]["content"] == "hey, what's up"


def test_buffer_sliding_window():
    buf = ChannelChatBuffer(max_length=2)
    m1 = make_mock_message("msg 1", channel_id=10, author_name="A", message_id=1)
    m2 = make_mock_message("msg 2", channel_id=10, author_name="B", message_id=2)
    m3 = make_mock_message("msg 3", channel_id=10, author_name="C", message_id=3)

    buf.add_message(m1)
    buf.add_message(m2)
    buf.add_message(m3)

    history = buf.get_chat_messages(10)
    content = "\n".join(turn["content"] for turn in history)
    assert "msg 1" not in content
    assert "msg 2" in content
    assert "msg 3" in content


def test_command_skipped_from_buffer():
    buf = ChannelChatBuffer(max_length=5)
    m1 = make_mock_message("normal text", channel_id=10)
    cmd = make_mock_message("?play song", channel_id=10)

    res1 = buf.add_message(m1)
    res2 = buf.add_message(cmd)

    assert res1 is not None
    assert res2 is None
    content = "\n".join(turn["content"] for turn in buf.get_chat_messages(10))
    assert "?play song" not in content


def test_buffer_hydrate_seeds_history():
    buf = ChannelChatBuffer(max_length=5)
    buf.hydrate(
        10,
        [
            CachedMessage(message_id=1, author_id=1, author_name="Alice", content="hi", timestamp=datetime.now(UTC)),
            CachedMessage(
                message_id=2, author_id=2, author_name="Nameless", content="yo", timestamp=datetime.now(UTC), is_bot=True
            ),
        ],
    )

    history = buf.get_chat_messages(10)
    assert [turn["role"] for turn in history] == ["user", "assistant"]
    assert "Alice: hi" in history[0]["content"]


def test_buffer_hydrate_respects_max_length():
    buf = ChannelChatBuffer(max_length=2)
    buf.hydrate(
        10,
        [
            CachedMessage(
                message_id=i, author_id=1, author_name="A", content=f"m{i}", timestamp=datetime.now(UTC)
            )
            for i in range(5)
        ],
    )
    content = "\n".join(turn["content"] for turn in buf.get_chat_messages(10))
    assert "m3" in content
    assert "m4" in content
    assert "m0" not in content


def test_buffer_remove_user():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("from alice", channel_id=10, author_id=1, author_name="Alice"))
    buf.add_message(make_mock_message("from bob", channel_id=10, author_id=2, author_name="Bob"))

    buf.remove_user(10, 1)
    content = "\n".join(turn["content"] for turn in buf.get_chat_messages(10))
    assert "from alice" not in content
    assert "from bob" in content
