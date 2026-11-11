from collections import deque
from collections.abc import Iterable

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
        self._prefixes = set(prefixes) if prefixes is not None else set()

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

        channel_id = message.channel.id
        if channel_id not in self._buffers:
            self._buffers[channel_id] = deque(maxlen=self._max_length)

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
        self._buffers[channel_id].append(cached)
        return cached

    def get_formatted_history(self, channel_id: int) -> str:
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return ""
        return "\n".join(msg.to_chat_line() for msg in buffer)

    def clear(self, channel_id: int) -> None:
        if channel_id in self._buffers:
            self._buffers[channel_id].clear()
