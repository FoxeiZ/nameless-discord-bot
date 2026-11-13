from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime

import discord

from nameless.command.chatbot.models import CachedMessage

__all__ = ["ChannelChatBuffer"]


class ChannelChatBuffer:
    def __init__(
        self,
        max_messages: int = 50,
        prefixes: Iterable[str] | None = None,
        *,
        max_length: int | None = None,
    ) -> None:
        limit = max_length if max_length is not None else max_messages
        self._buffers: dict[int, deque[CachedMessage]] = {}
        self._max_length = max(1, limit)
        self._prefixes: set[str] = set(prefixes) if prefixes is not None else set()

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
        if not raw_text or self.is_command_message(raw_text):
            return None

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

    def get_chat_messages(self, channel_id: int) -> list[dict[str, str]]:
        """Return the buffered channel history as role-tagged chat turns.

        Consecutive messages from the same role are merged into one turn so the
        resulting list alternates naturally. Human turns are prefixed with the
        author name for group-chat attribution.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return []

        messages: list[dict[str, str]] = []
        for msg in buffer:
            role = "assistant" if msg.is_bot else "user"
            content = msg.content if msg.is_bot else msg.to_chat_line()
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] = f"{messages[-1]['content']}\n{content}"
            else:
                messages.append({"role": role, "content": content})
        return messages

    def clear(self, channel_id: int) -> None:
        if channel_id in self._buffers:
            self._buffers[channel_id].clear()

    def remove_user(self, channel_id: int, user_id: int) -> None:
        """Drop every buffered line authored by a user in one channel."""
        buffer = self._buffers.get(channel_id)
        if buffer is None:
            return
        self._buffers[channel_id] = deque(
            (msg for msg in buffer if msg.author_id != user_id),
            maxlen=self._max_length,
        )
