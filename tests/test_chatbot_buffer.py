from datetime import UTC, datetime, timedelta
from itertools import count
from unittest.mock import MagicMock

import discord
import pytest
from nameless.command.chatbot.buffer import ChannelChatBuffer, with_referenced_turn
from nameless.command.chatbot.models import IMAGE_PLACEHOLDER, CachedMessage, ChatTurn

_message_ids = count(1000)


def _next_message_id() -> int:
    """A fresh id per mock message, because real Discord ids never collide."""
    return next(_message_ids)


def text_of(history: list[ChatTurn]) -> str:
    """Flatten turn content (string or multimodal parts) into one string for asserts."""
    lines: list[str] = []
    for turn in history:
        content = turn["content"]
        if isinstance(content, str):
            lines.append(content)
        else:
            lines.extend(part["text"] for part in content if part["type"] == "text")
    return "\n".join(lines)


def make_mock_message(
    content: str,
    channel_id: int = 100,
    author_id: int = 200,
    author_name: str = "Alice",
    message_id: int | None = None,
    is_bot: bool = False,
    reply_to: str | None = None,
    reply_message_id: int | None = None,
    image_urls: list[str] | None = None,
    image_content_type: str = "image/png",
    embed_image: str | None = None,
    embed_thumbnail: str | None = None,
    embed_video: str | None = None,
) -> discord.Message:
    # real message ids are unique, so an unset id gets a fresh one rather than colliding
    if message_id is None:
        message_id = _next_message_id()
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

    attachments = []
    for url in image_urls or []:
        attachment = MagicMock()
        attachment.url = url
        attachment.filename = url.rsplit("/", 1)[-1] or "image"
        attachment.content_type = image_content_type
        attachments.append(attachment)
    msg.attachments = attachments

    embed = MagicMock()
    embed.image.url = embed_image
    embed.thumbnail.url = embed_thumbnail
    embed.video.url = embed_video
    msg.embeds = [embed] if (embed_image or embed_thumbnail or embed_video) else []

    if reply_to or reply_message_id is not None:
        ref = MagicMock()
        ref.message_id = reply_message_id
        if reply_to:
            resolved_msg = MagicMock(spec=discord.Message)
            resolved_msg.author = MagicMock(spec=discord.Member)
            resolved_msg.author.display_name = reply_to
            ref.resolved = resolved_msg
        else:
            ref.resolved = None
        msg.reference = ref
    else:
        msg.reference = None

    return msg


def image_urls_of(history: list[ChatTurn]) -> list[str]:
    """Every image URL actually embedded in the outgoing turns."""
    urls: list[str] = []
    for turn in history:
        content = turn["content"]
        if isinstance(content, list):
            urls.extend(part["image_url"]["url"] for part in content if part["type"] == "image_url")
    return urls


def test_a_message_with_an_attachment_is_not_dropped_as_a_command():
    """A photo post is chat, not a command, even when it starts with a bot prefix.

    A caption beginning with a configured prefix was dropped whole, taking the upload and
    the question with it, so the bot never saw the message.
    """
    buf = ChannelChatBuffer(max_length=5)
    message = make_mock_message("!look at this photo", channel_id=10, image_urls=["https://cdn.example/a.png"])

    cached = buf.add_message(message)

    assert cached is not None
    assert cached.attachment_urls == ["https://cdn.example/a.png"]


def test_an_unviewable_attachment_is_noted_in_the_line():
    """A file the bot cannot decode must be visible as a file, not as silence.

    Otherwise the model sees a bare question about a picture and truthfully says it sees
    nothing, which reads as the bot ignoring the upload.
    """
    buf = ChannelChatBuffer(max_length=5)
    message = make_mock_message("can you see this?", channel_id=10)
    raw = MagicMock()
    raw.filename = "IMG_0001.ARW"
    raw.content_type = None
    raw.url = "https://cdn.example/x.arw"
    message.attachments = [raw]

    cached = buf.add_message(message)

    assert cached is not None
    assert cached.attachment_urls == []
    assert "IMG_0001.ARW" in cached.content


def test_an_unviewable_attachment_alone_is_still_buffered():
    """A raw upload with no caption must not vanish from the conversation."""
    buf = ChannelChatBuffer(max_length=5)
    message = make_mock_message("", channel_id=10)
    raw = MagicMock()
    raw.filename = "IMG_0001.ARW"
    raw.content_type = None
    raw.url = "https://cdn.example/x.arw"
    message.attachments = [raw]

    cached = buf.add_message(message)

    assert cached is not None
    assert "IMG_0001.ARW" in cached.content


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
    content = text_of(history)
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
    content = text_of(buf.get_chat_messages(10))
    assert "?play song" not in content


def test_buffer_hydrate_seeds_history():
    buf = ChannelChatBuffer(max_length=5)
    buf.hydrate(
        10,
        [
            CachedMessage(message_id=1, author_id=1, author_name="Alice", content="hi", timestamp=datetime.now(UTC)),
            CachedMessage(
                message_id=2,
                author_id=2,
                author_name="Nameless",
                content="yo",
                timestamp=datetime.now(UTC),
                is_bot=True,
            ),
        ],
    )

    history = buf.get_chat_messages(10)
    assert [turn["role"] for turn in history] == ["user", "assistant"]
    assert "Alice: hi" in text_of(history)


def test_buffer_hydrate_respects_max_length():
    buf = ChannelChatBuffer(max_length=2)
    buf.hydrate(
        10,
        [
            CachedMessage(message_id=i, author_id=1, author_name="A", content=f"m{i}", timestamp=datetime.now(UTC))
            for i in range(5)
        ],
    )
    content = text_of(buf.get_chat_messages(10))
    assert "m3" in content
    assert "m4" in content
    assert "m0" not in content


def test_buffer_remove_user():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("from alice", channel_id=10, author_id=1, author_name="Alice"))
    buf.add_message(make_mock_message("from bob", channel_id=10, author_id=2, author_name="Bob"))

    buf.remove_user(10, 1)
    content = text_of(buf.get_chat_messages(10))
    assert "from alice" not in content
    assert "from bob" in content


def test_buffer_reset_and_reset_all():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("hi", channel_id=10))
    buf.add_message(make_mock_message("yo", channel_id=20))

    assert buf.reset(10) == 1
    assert buf.get_chat_messages(10) == []
    assert buf.get_chat_messages(20) != []

    assert buf.reset_all() == 1
    assert buf.get_chat_messages(20) == []


def test_buffer_image_attachment_becomes_multimodal_turn():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(
        make_mock_message("look at this", channel_id=10, image_urls=["https://cdn.example/a.png"]),
    )

    history = buf.get_chat_messages(10)
    content = history[0]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert "look at this" in content[0]["text"]
    assert content[1] == {"type": "image_url", "image_url": {"url": "https://cdn.example/a.png"}}


def test_a_non_image_attachment_is_not_treated_as_an_image():
    """A camera raw has no image content type and must not be sent as image data.

    A raw file is sensor data, not a decodable image; offering it to the vision endpoint
    would fail the whole request rather than just that one part.
    """
    buf = ChannelChatBuffer(max_length=5)
    message = make_mock_message("can you see this?", channel_id=10)
    raw = MagicMock()
    raw.filename = "IMG_0001.ARW"
    raw.content_type = None
    raw.url = "https://cdn.example/x.arw"
    message.attachments = [raw]

    cached = buf.add_message(message)

    assert cached is not None
    assert cached.attachment_urls == []


@pytest.mark.parametrize(
    ("url", "content_type", "expected_name"),
    [
        ("https://cdn.example/brandbird.gif", "image/gif", "brandbird.gif"),
        ("https://cdn.example/photo.heic", "image/heic", "photo.heic"),
    ],
)
def test_unsupported_image_attachments_are_marked_unviewable(url: str, content_type: str, expected_name: str):
    """Unsupported image MIME types are treated as unviewable instead of sent to vision."""
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message("look", channel_id=10, image_urls=[url], image_content_type=content_type)
    )

    assert cached is not None
    assert cached.attachment_urls == []
    assert f"[attached file the bot cannot view: {expected_name}]" in cached.content


def test_buffer_attachment_only_message_is_kept():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(make_mock_message("", channel_id=10, image_urls=["https://cdn.example/a.png"]))
    assert cached is not None
    assert cached.content == ""


def test_buffer_vision_disabled_ignores_attachments():
    buf = ChannelChatBuffer(max_length=5, collect_attachments=False)
    assert buf.add_message(make_mock_message("", channel_id=10, image_urls=["https://cdn.example/a.png"])) is None
    cached = buf.add_message(make_mock_message("text only", channel_id=10, image_urls=["https://cdn.example/a.png"]))
    assert cached is not None
    assert cached.attachment_urls == []


def test_buffer_embed_image_becomes_multimodal_turn():
    """A pasted link whose embed carries an image is seen like an upload."""
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "are you able to see this image?",
            channel_id=10,
            embed_image="https://cdn.example/preview.png",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://cdn.example/preview.png"]


def test_buffer_embed_thumbnail_is_collected():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "",
            channel_id=10,
            embed_thumbnail="https://cdn.example/thumb.jpg",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://cdn.example/thumb.jpg"]


def test_buffer_embed_dedupes_against_attachment():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "look",
            channel_id=10,
            image_urls=["https://cdn.example/same.png"],
            embed_image="https://cdn.example/same.png",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://cdn.example/same.png"]


def test_buffer_ignores_non_image_embed_urls():
    """Embed URLs are collected as candidates; validation happens when fetching.

    A link-preview logo without an image extension is still a candidate here, and the
    fetcher drops it because the response is not ``image/*``. This test pins that the
    buffer itself does not silently drop embed URLs, and that dedupe still applies.
    """
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "check this article",
            channel_id=10,
            embed_image="https://news.example/favicon",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://news.example/favicon"]


def test_buffer_embed_video_url_is_collected():
    """gifv-style previews put the media on embed.video, which must be collected."""
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "twitter gif",
            channel_id=10,
            embed_video="https://video.twimg.com/tweet/abc.mp4",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://video.twimg.com/tweet/abc.mp4"]


def test_buffer_embed_url_with_query_is_still_an_image():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message(
            "",
            channel_id=10,
            embed_image="https://cdn.example/a.png?format=webp&width=400",
        ),
    )
    assert cached is not None
    assert cached.attachment_urls == ["https://cdn.example/a.png?format=webp&width=400"]


def test_buffer_keeps_only_newest_image():
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(
        make_mock_message("first image", channel_id=10, message_id=1, image_urls=["https://cdn.example/old.png"])
    )
    buf.add_message(
        make_mock_message("second image", channel_id=10, message_id=2, image_urls=["https://cdn.example/new.png"])
    )

    history = buf.get_chat_messages(10)
    assert image_urls_of(history) == ["https://cdn.example/new.png"]
    content = text_of(history)
    assert "first image" in content
    assert IMAGE_PLACEHOLDER in content
    assert "second image" in content


def test_buffer_reembeds_image_a_later_message_replies_to():
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(
        make_mock_message("old picture", channel_id=10, message_id=1, image_urls=["https://cdn.example/old.png"])
    )
    buf.add_message(
        make_mock_message("new picture", channel_id=10, message_id=2, image_urls=["https://cdn.example/new.png"])
    )
    buf.add_message(
        make_mock_message(
            "what about the old one",
            channel_id=10,
            message_id=3,
            reply_to="Alice",
            reply_message_id=1,
        )
    )

    history = buf.get_chat_messages(10)
    assert image_urls_of(history) == ["https://cdn.example/old.png", "https://cdn.example/new.png"]


def test_buffer_does_not_reembed_an_image_replied_to_by_an_earlier_message():
    """Only a later reply re-embeds an image; a reply pointing forward proves nothing."""
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(
        make_mock_message(
            "citing a future message",
            channel_id=10,
            message_id=1,
            reply_to="Alice",
            reply_message_id=2,
        )
    )
    buf.add_message(
        make_mock_message("fresh image", channel_id=10, message_id=2, image_urls=["https://cdn.example/new.png"])
    )

    assert image_urls_of(buf.get_chat_messages(10)) == ["https://cdn.example/new.png"]


def test_buffer_collapsed_image_only_message_keeps_a_body():
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(make_mock_message("", channel_id=10, message_id=1, image_urls=["https://cdn.example/a.png"]))
    buf.add_message(make_mock_message("chatting", channel_id=10, message_id=2))
    buf.add_message(make_mock_message("", channel_id=10, message_id=3, image_urls=["https://cdn.example/b.png"]))

    history = buf.get_chat_messages(10)
    assert image_urls_of(history) == ["https://cdn.example/b.png"]
    assert IMAGE_PLACEHOLDER in text_of(history)


def test_buffer_captures_reply_target_id():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(
        make_mock_message("replying", channel_id=10, message_id=2, reply_to="Alice", reply_message_id=1)
    )
    assert cached is not None
    assert cached.reply_to_message_id == 1

    plain = buf.add_message(make_mock_message("not a reply", channel_id=10, message_id=3))
    assert plain is not None
    assert plain.reply_to_message_id is None


def test_buffer_holds_message():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("hi", channel_id=10, message_id=42))

    assert buf.holds_message(10, 42) is True
    assert buf.holds_message(10, 43) is False
    assert buf.holds_message(999, 42) is False


def test_buffer_add_message_is_idempotent_on_a_repeat_id():
    """A backfilled line can arrive again from the gateway; it must not duplicate.

    Returning the existing line (not None) matters because a caller treats None as
    "nothing to do" and would silently skip a reply.
    """
    buf = ChannelChatBuffer(max_length=5)
    first = buf.add_message(make_mock_message("hi", channel_id=10, message_id=42))
    again = buf.add_message(make_mock_message("hi", channel_id=10, message_id=42))

    assert again is first
    assert buf.count(10) == 1


def test_buffer_merge_orders_by_id_and_reports_new_lines():
    buf = ChannelChatBuffer(max_length=5)
    older = CachedMessage(
        message_id=100,
        author_id=1,
        author_name="Alice",
        content="older",
        timestamp=datetime.now(UTC),
    )
    newer = CachedMessage(
        message_id=300,
        author_id=1,
        author_name="Alice",
        content="newer",
        timestamp=datetime.now(UTC),
    )

    assert buf.merge_messages(10, [newer, older]) == 2
    assert [msg.content for msg in buf.get_cached(10)] == ["older", "newer"]


def test_buffer_merge_skips_ids_already_present():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("hi", channel_id=10, message_id=42))
    duplicate = CachedMessage(
        message_id=42,
        author_id=1,
        author_name="Alice",
        content="hi",
        timestamp=datetime.now(UTC),
    )
    fresh = CachedMessage(
        message_id=43,
        author_id=1,
        author_name="Alice",
        content="later",
        timestamp=datetime.now(UTC),
    )

    assert buf.merge_messages(10, [duplicate, fresh]) == 1
    assert buf.count(10) == 2


def test_buffer_merge_keeps_the_newest_when_over_the_limit():
    """Backfilling more than the buffer holds must drop the oldest, not the trigger."""
    buf = ChannelChatBuffer(max_length=3)
    messages = [
        CachedMessage(
            message_id=100 + index,
            author_id=1,
            author_name="Alice",
            content=str(index),
            timestamp=datetime.now(UTC),
        )
        for index in range(5)
    ]

    buf.merge_messages(10, messages)

    assert [msg.content for msg in buf.get_cached(10)] == ["2", "3", "4"]


def test_buffer_treats_an_allowed_bot_as_a_participant():
    """A listed bot's line must be a user turn with a name, not the assistant's voice."""
    buf = ChannelChatBuffer(max_length=5, allowed_bot_ids=[4000])
    cached = buf.add_message(make_mock_message("hello", author_id=4000, is_bot=True))

    assert cached is not None
    assert cached.is_bot is False
    history = buf.get_chat_messages(100)
    assert history[0]["role"] == "user"
    assert "Alice" in str(history[0]["content"])


def test_buffer_keeps_an_unlisted_bot_as_the_assistant():
    buf = ChannelChatBuffer(max_length=5)
    cached = buf.add_message(make_mock_message("hello", author_id=4000, is_bot=True))

    assert cached is not None
    assert cached.is_bot is True


def test_buffer_update_attachments_fills_a_late_link_preview():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("https://example.invalid/gif", message_id=42))

    assert buf.update_attachments(100, 42, ["https://cdn.example/x.webp"]) is True
    assert image_urls_of(buf.get_chat_messages(100)) == ["https://cdn.example/x.webp"]
    assert buf.update_attachments(100, 42, ["https://cdn.example/x.webp"]) is False
    assert buf.update_attachments(100, 99, ["https://cdn.example/y.webp"]) is False


def test_buffer_line_has_images_distinguishes_buffered_from_imaged():
    buf = ChannelChatBuffer(max_length=5)
    buf.add_message(make_mock_message("https://example.invalid/gif", message_id=42))
    buf.add_message(make_mock_message("look", message_id=43, image_urls=["https://cdn.example/x.png"]))

    assert buf.holds_message(100, 42) is True
    assert buf.line_has_images(100, 42) is False
    assert buf.line_has_images(100, 43) is True
    assert buf.line_has_images(100, 99) is False


def test_recent_authors_counts_distinct_humans_only():
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(make_mock_message("one", author_id=1, message_id=1))
    buf.add_message(make_mock_message("two", author_id=2, message_id=2))
    buf.add_message(make_mock_message("again", author_id=1, message_id=3))
    buf.add_message(make_mock_message("bot line", author_id=9, message_id=4, is_bot=True))

    assert buf.recent_authors(100, 60.0) == {1, 2}
    assert buf.recent_authors(999, 60.0) == set()


def test_recent_authors_ignores_lines_outside_the_window():
    buf = ChannelChatBuffer(max_length=10)
    now = datetime.now(UTC)
    buf.hydrate(
        100,
        [
            CachedMessage(
                message_id=1,
                author_id=1,
                author_name="Alice",
                content="old",
                timestamp=now - timedelta(seconds=120),
            ),
            CachedMessage(
                message_id=2,
                author_id=2,
                author_name="Bob",
                content="new",
                timestamp=now,
            ),
        ],
    )

    assert buf.recent_authors(100, 60.0) == {2}


def test_last_message_id_from_returns_the_newest_match():
    buf = ChannelChatBuffer(max_length=10)
    buf.add_message(make_mock_message("one", author_id=1, message_id=11))
    buf.add_message(make_mock_message("two", author_id=2, message_id=12))
    buf.add_message(make_mock_message("three", author_id=1, message_id=13))

    assert buf.last_message_id_from(100, 1) == 13
    assert buf.last_message_id_from(100, 2) == 12
    assert buf.last_message_id_from(100, 3) is None
    assert buf.last_message_id_from(999, 1) is None


def test_with_referenced_turn_prepends_older_message():
    history: list[ChatTurn] = [{"role": "assistant", "content": "earlier reply"}]
    referenced = CachedMessage(
        message_id=1,
        author_id=1,
        author_name="Alice",
        content="look at this",
        timestamp=datetime.now(UTC),
        attachment_urls=["https://cdn.example/old.png"],
    )

    merged = with_referenced_turn(history, referenced)

    assert [turn["role"] for turn in merged] == ["user", "assistant"]
    content = merged[0]["content"]
    assert isinstance(content, list)
    assert content[1] == {"type": "image_url", "image_url": {"url": "https://cdn.example/old.png"}}


def test_with_referenced_turn_merges_into_leading_user_turn():
    history: list[ChatTurn] = [{"role": "user", "content": "follow-up text"}]
    referenced = CachedMessage(
        message_id=1,
        author_id=1,
        author_name="Alice",
        content="look at this",
        timestamp=datetime.now(UTC),
        attachment_urls=["https://cdn.example/old.png"],
    )

    merged = with_referenced_turn(history, referenced)

    assert len(merged) == 1
    assert merged[0]["role"] == "user"
    content = merged[0]["content"]
    assert isinstance(content, list)
    assert image_urls_of(merged) == ["https://cdn.example/old.png"]
    assert "follow-up text" in text_of(merged)
