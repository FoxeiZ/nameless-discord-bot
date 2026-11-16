import logging
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Literal

import discord

from nameless.command.chatbot.models import CachedMessage, ChatTurn, ContentPart

__all__ = ["ChannelChatBuffer", "with_referenced_turn"]

logger = logging.getLogger(__name__)


class ChannelChatBuffer:
    def __init__(
        self,
        max_messages: int = 50,
        prefixes: Iterable[str] | None = None,
        *,
        max_length: int | None = None,
        collect_attachments: bool = True,
        allowed_bot_ids: Iterable[int] | None = None,
    ) -> None:
        limit = max_length if max_length is not None else max_messages
        self._buffers: dict[int, deque[CachedMessage]] = {}
        self._max_length = max(1, limit)
        self._prefixes: set[str] = set(prefixes) if prefixes is not None else set()
        self._collect_attachments = collect_attachments
        self._allowed_bot_ids: set[int] = set(allowed_bot_ids) if allowed_bot_ids is not None else set()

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
        cached = self.describe_message(message)
        if cached is None:
            return None
        # a backfilled line can arrive again from the gateway, so a repeat of a known id
        # must return the existing line rather than duplicating it or reporting nothing
        existing = self._find(message.channel.id, cached.message_id)
        if existing is not None:
            return existing
        return self._append(message.channel.id, cached)

    def describe_message(self, message: discord.Message) -> CachedMessage | None:
        """Build a cacheable line from a Discord message without buffering it."""
        raw_text = message.clean_content.strip()
        attachments = _image_urls(message) if self._collect_attachments else []
        # a file the bot cannot open is still part of the conversation, so it is named in
        # the line; otherwise the model sees a question about a picture and no picture
        unviewable = _unviewable_filenames(message) if self._collect_attachments else []
        if not raw_text and not attachments and not unviewable:
            return None
        # an upload is chat even when it begins with a command prefix, such as a photo
        # posted with a leading "!": dropping those loses the picture and the question
        has_upload = bool(attachments or unviewable or message.attachments)
        if raw_text and not has_upload and self.is_command_message(raw_text):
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

        content = raw_text
        if unviewable:
            note = "[attached file the bot cannot view: " + ", ".join(unviewable) + "]"
            content = f"{raw_text}\n{note}" if raw_text else note

        return CachedMessage(
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=content,
            timestamp=message.created_at,
            reply_to_name=reply_name,
            reply_to_message_id=_reply_target_id(message),
            # a listed bot is a participant, so its line must be a user turn with a name
            # rather than the assistant's own voice
            is_bot=message.author.bot and message.author.id not in self._allowed_bot_ids,
            attachment_urls=attachments,
        )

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

    def _find(self, channel_id: int, message_id: int) -> CachedMessage | None:
        """The buffered line for an id, or None. A zero id is never matched."""
        if not message_id:
            return None
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return None
        for msg in buffer:
            if msg.message_id == message_id:
                return msg
        return None

    def get_cached(self, channel_id: int) -> list[CachedMessage]:
        """The buffered lines for a channel, oldest first."""
        buffer = self._buffers.get(channel_id)
        return list(buffer) if buffer else []

    def merge_messages(self, channel_id: int, messages: Iterable[CachedMessage]) -> int:
        """Fold lines into the buffer by id, keeping chronological order.

        Used to backfill what was said while the bot was down. Ids already present win,
        so a line is never duplicated, and only the newest ``max_length`` lines survive.
        Returns how many lines were new.
        """
        combined = self.get_cached(channel_id)
        seen = {msg.message_id for msg in combined if msg.message_id}
        added = 0
        for msg in messages:
            if msg.message_id and msg.message_id in seen:
                continue
            combined.append(msg)
            if msg.message_id:
                seen.add(msg.message_id)
            added += 1

        # real snowflakes are chronological; an unknown (zero) id sorts last, not first
        combined.sort(key=lambda msg: (msg.message_id == 0, msg.message_id))
        if len(combined) > self._max_length:
            combined = combined[-self._max_length :]

        self._buffers[channel_id] = deque(combined, maxlen=self._max_length)
        return added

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
        author name for group-chat attribution.

        Images are resent on every request, so only two are kept in context: the
        newest image-bearing line, and any line that a later message replies to.
        Every other image collapses to a text placeholder.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return []

        cached_messages = list(buffer)
        keep_images = _kept_image_ids(cached_messages)

        messages: list[ChatTurn] = []
        for msg in cached_messages:
            role: Literal["user", "assistant"] = "assistant" if msg.is_bot else "user"
            content = msg.to_content(include_images=msg.message_id in keep_images)
            if messages and messages[-1]["role"] == role:
                messages[-1]["content"] = _merge_content(messages[-1]["content"], content)
            else:
                messages.append({"role": role, "content": content})
        return messages

    def holds_message(self, channel_id: int, message_id: int) -> bool:
        """Whether a message id is currently buffered for a channel."""
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return False
        return any(msg.message_id == message_id for msg in buffer)

    def line_has_images(self, channel_id: int, message_id: int) -> bool:
        """Whether a buffered line already has image urls attached.

        Distinguishes "we already have this line's image" from "the line is buffered
        but its preview never arrived", so the latter can still be recovered.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return False
        return any(msg.message_id == message_id and msg.attachment_urls for msg in buffer)

    def update_attachments(self, channel_id: int, message_id: int, urls: list[str]) -> bool:
        """Attach image urls to an already-buffered line. Returns whether it changed.

        Discord often delivers a link preview in a later message update, so a line can
        be buffered before its embed exists. This fills that line in once the preview
        arrives, without reordering or duplicating it.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return False
        for msg in buffer:
            if msg.message_id != message_id:
                continue
            if msg.attachment_urls == urls:
                return False
            msg.attachment_urls = urls
            return True
        return False

    def preview_image_urls(self, message: discord.Message) -> list[str]:
        """Image urls on a message right now, without buffering it or checking for commands.

        Used when a link preview turns up on a message that is already buffered: the line
        exists, so only the image urls it gained are wanted.
        """
        if not self._collect_attachments:
            return []
        return _image_urls(message)

    def recent_authors(self, channel_id: int, window_seconds: float) -> set[int]:
        """Distinct non-bot authors with a buffered line inside the window.

        The bot's own lines are excluded so a long reply cannot make a quiet
        one-to-one conversation look crowded.
        """
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return set()

        now = datetime.now(UTC)
        authors: set[int] = set()
        for msg in buffer:
            if msg.is_bot:
                continue
            stamp = msg.timestamp if msg.timestamp.tzinfo is not None else msg.timestamp.replace(tzinfo=UTC)
            if (now - stamp).total_seconds() <= window_seconds:
                authors.add(msg.author_id)
        return authors

    def last_message_id_from(self, channel_id: int, author_id: int) -> int | None:
        """Newest buffered message id from one author, or None when they have none."""
        buffer = self._buffers.get(channel_id)
        if not buffer:
            return None
        for msg in reversed(buffer):
            if msg.author_id == author_id and msg.message_id:
                return msg.message_id
        return None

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

    def channel_ids(self) -> set[int]:
        """Channels that currently hold buffered lines."""
        return set(self._buffers)

    def remove_user(self, channel_id: int, user_id: int) -> None:
        """Drop every buffered line authored by a user in one channel."""
        buffer = self._buffers.get(channel_id)
        if buffer is None:
            return
        self._buffers[channel_id] = deque(
            (msg for msg in buffer if msg.author_id != user_id),
            maxlen=self._max_length,
        )


def with_referenced_turn(history: list[ChatTurn], referenced: CachedMessage) -> list[ChatTurn]:
    """Fold a fetched older message into history, ahead of the buffered turns.

    The referenced message predates everything buffered, so it is prepended. If the
    first buffered turn has the same role, the two are merged so roles still alternate.
    """
    role: Literal["user", "assistant"] = "assistant" if referenced.is_bot else "user"
    content = referenced.to_content()
    if history and history[0]["role"] == role:
        return [{"role": role, "content": _merge_content(content, history[0]["content"])}, *history[1:]]
    return [{"role": role, "content": content}, *history]


def _kept_image_ids(messages: list[CachedMessage]) -> set[int]:
    """Ids of image lines that stay embedded: the newest one and referenced ones."""
    image_positions = {msg.message_id: index for index, msg in enumerate(messages) if msg.attachment_urls}
    if not image_positions:
        return set()

    keep = {max(image_positions, key=image_positions.__getitem__)}
    for index, msg in enumerate(messages):
        target = msg.reply_to_message_id
        if target is None:
            continue
        position = image_positions.get(target)
        if position is not None and position < index:
            keep.add(target)
    return keep


def _reply_target_id(message: discord.Message) -> int | None:
    """The referenced message id, when the reference actually carries one."""
    reference = message.reference
    if reference is None:
        return None
    target = reference.message_id
    return target if isinstance(target, int) else None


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


def _unviewable_filenames(message: discord.Message) -> list[str]:
    """Filenames of attachments that are not images the bot can fetch.

    A camera raw or archive arrives with no image content type, so ``_image_urls`` skips
    it. Naming it keeps the upload visible in the line instead of leaving the model to
    answer a question about a picture it was never shown.
    """
    names: list[str] = []
    for attachment in message.attachments:
        content_type = (attachment.content_type or "").split(";")[0].strip().lower()
        if content_type.startswith("image/"):
            continue
        filename = attachment.filename
        if isinstance(filename, str) and filename.strip():
            names.append(filename.strip())
    return names


def _image_urls(message: discord.Message) -> list[str]:
    """Return candidate image URLs from a message's attachments and link embeds.

    Attachments are trusted by their ``image/`` content type. Embeds expose a direct
    ``image`` or ``thumbnail`` (and sometimes a ``video`` for gif-style previews) but
    carry no content type, so every embed URL is treated as a candidate; the caller
    verifies the real content type when it fetches the bytes. Results are deduped.
    """
    urls: list[str] = []
    for attachment in message.attachments:
        content_type = attachment.content_type or ""
        if content_type.startswith("image/"):
            urls.append(attachment.url)

    for embed in message.embeds:
        for media in (embed.image, embed.thumbnail, embed.video):
            candidate = media.url
            if candidate:
                urls.append(candidate)

    return _dedupe(urls)


def _dedupe(urls: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            result.append(url)
    return result
