import logging
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime

import discord

from nameless.command.chatbot.models import CachedMessage, ChatTurn, ContentPart

__all__ = ["ChannelChatBuffer"]

logger = logging.getLogger(__name__)


class ChannelChatBuffer:
    def __init__(
        self,
        max_messages: int = 50,
        prefixes: Iterable[str] | None = None,
        *,
        max_length: int | None = None,
        collect_attachments: bool = True,
    ) -> None:
        limit = max_length if max_length is not None else max_messages
        self._buffers: dict[int, deque[CachedMessage]] = {}
        self._max_length = max(1, limit)
        self._prefixes: set[str] = set(prefixes) if prefixes is not None else set()
        self._collect_attachments = collect_attachments

    @property
    def max_length(self) -> int:
        return self._max_length

    @property
    def max_messages(self) -> int:
        return self._max_length

    def is_command_message(self, content: str) -> bool:
        trimmed = content.strip()
        if not trimmed:
            return False

        # check known bot prefixes
        for prefix in self._prefixes:
            if trimmed.startswith(prefix):
                return True

        # common discord bot prefixes
        return trimmed.startswith(("/", "!", "?", "nl."))

    def add_message(self, message: discord.Message) -> CachedMessage | None:
        raw_text = message.clean_content.strip()
        attachments = _image_urls(message) if self._collect_attachments else []
        if not raw_text and not attachments:
            return None
        if raw_text and self.is_command_message(raw_text):
            return None

        if attachments:
            logger.debug(
                "Collected %d image url(s) for message %s in channel %s: %s",
                len(attachments),
                message.id,
                message.channel.id,
                attachments,
            )

        reply_name: str | None = None
        if message.reference and message.reference.resolved:
            resolved = message.reference.resolved
            if isinstance(resolved, discord.Message):
                reply_name = resolved.author.display_name

        cached = CachedMessage(
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=raw_text,
            timestamp=message.created_at,
            reply_to_name=reply_name,
            is_bot=message.author.bot,
            attachment_urls=attachments,
        )
        return self._append(message.channel.id, cached)

    def add_bot_message(
        self,
        channel_id: int,
        author_name: str,
        content: str,
        author_id: int = 0,
        message_id: int = 0,
    ) -> CachedMessage | None:
        raw_text = content.strip()
        if not raw_text:
            return None

        cached = CachedMessage(
            message_id=message_id,
            author_id=author_id,
            author_name=author_name,
            content=raw_text,
            timestamp=datetime.now(UTC),
            is_bot=True,
        )
        return self._append(channel_id, cached)

    def _append(self, channel_id: int, cached: CachedMessage) -> CachedMessage:
        if channel_id not in self._buffers:
            self._buffers[channel_id] = deque(maxlen=self._max_length)
        self._buffers[channel_id].append(cached)
        return cached

    def hydrate(self, channel_id: int, messages: Iterable[CachedMessage]) -> None:
        """Seed a channel buffer from persisted messages, oldest first.

        Replaces any in-memory history for the channel so a restart does not
        double-count lines that are already stored.
        """
        buffer: deque[CachedMessage] = deque(maxlen=self._max_length)
        buffer.extend(messages)
        self._buffers[channel_id] = buffer

    def get_chat_messages(self, channel_id: int) -> list[ChatTurn]:
        """Return the buffered channel history as role-tagged chat turns.

        Consecutive messages from the same role are merged into one turn so the
        resulting list alternates naturally. Human turns are prefixed with the
        author name for group-chat attribution. A line that carries images keeps
        its text and adds the image parts.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return []

        messages: list[ChatTurn] = []
        for msg in buffer:
            role = "assistant" if msg.is_bot else "user"
            content = msg.to_content()
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] = _merge_content(messages[-1]["content"], content)
            else:
                messages.append({"role": role, "content": content})
        return messages

    def clear(self, channel_id: int) -> None:
        if channel_id in self._buffers:
            self._buffers[channel_id].clear()

    def count(self, channel_id: int) -> int:
        """Return the number of buffered lines for a channel."""
        return len(self._buffers.get(channel_id, ()))

    def reset(self, channel_id: int) -> int:
        """Drop the whole in-memory buffer for a channel. Returns the lines removed."""
        removed = len(self._buffers.pop(channel_id, deque()))
        return removed

    def reset_all(self) -> int:
        """Drop every channel's in-memory buffer. Returns the total lines removed."""
        removed = sum(len(buffer) for buffer in self._buffers.values())
        self._buffers.clear()
        return removed

    def remove_user(self, channel_id: int, user_id: int) -> None:
        """Drop every buffered line authored by a user in one channel."""
        buffer = self._buffers.get(channel_id)
        if buffer is None:
            return
        self._buffers[channel_id] = deque(
            (msg for msg in buffer if msg.author_id != user_id),
            maxlen=self._max_length,
        )


def _merge_content(
    existing: str | list[ContentPart],
    incoming: str | list[ContentPart],
) -> str | list[ContentPart]:
    """Concatenate two turn contents, keeping a text-only pair as a plain string."""
    if isinstance(existing, str) and isinstance(incoming, str):
        return f"{existing}\n{incoming}"

    parts: list[ContentPart] = []
    if isinstance(existing, str):
        parts.append({"type": "text", "text": existing})
    else:
        parts.extend(existing)
    if isinstance(incoming, str):
        parts.append({"type": "text", "text": incoming})
    else:
        parts.extend(incoming)
    return parts


def _image_urls(message: discord.Message) -> list[str]:
    """Return direct image URLs from a message's attachments and link embeds.

    Attachments are trusted by their ``image/`` content type. Embeds carry no content
    type, so their image and thumbnail URLs are gated by file extension to avoid
    picking up site logos or avatars from link previews.
    """
    urls: list[str] = []
    for attachment in message.attachments:
        content_type = attachment.content_type or ""
        if content_type.startswith("image/"):
            urls.append(attachment.url)

    for embed in message.embeds:
        for media in (embed.image, embed.thumbnail):
            candidate = media.url
            if candidate and _looks_like_image_url(candidate):
                urls.append(candidate)

    return _dedupe(urls)


_IMAGE_EXTENSIONS = (".gif", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".avif")


def _looks_like_image_url(url: str) -> bool:
    path = url.split("?", maxsplit=1)[0].lower()
    return path.endswith(_IMAGE_EXTENSIONS)


def _dedupe(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result
