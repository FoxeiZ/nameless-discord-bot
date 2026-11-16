from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypedDict

__all__ = [
    "IMAGE_PLACEHOLDER",
    "CachedMessage",
    "ChatTurn",
    "ContentPart",
    "GuildChatbotState",
    "ImagePart",
    "TextPart",
]

IMAGE_PLACEHOLDER = "[sent an image]"


class ImageUrl(TypedDict):
    url: str


class TextPart(TypedDict):
    type: Literal["text"]
    text: str


class ImagePart(TypedDict):
    type: Literal["image_url"]
    image_url: ImageUrl


ContentPart = TextPart | ImagePart


class ChatTurn(TypedDict):
    """One role-tagged turn sent to the model; content is text or multimodal parts.

    ``role`` is narrowed to the two roles the bot actually produces, so a turn can be
    handed to the SDK's message types without a cast.
    """

    role: Literal["user", "assistant"]
    content: str | list[ContentPart]


@dataclass(slots=True)
class CachedMessage:
    message_id: int
    author_id: int
    author_name: str
    content: str
    timestamp: datetime
    reply_to_name: str | None = None
    reply_to_message_id: int | None = None
    is_bot: bool = False
    attachment_urls: list[str] = field(default_factory=list[str])

    def to_chat_line(self) -> str:
        reply_context = f" (replying to {self.reply_to_name})" if self.reply_to_name else ""
        stamp = self.timestamp.astimezone().strftime("%H:%M")
        return f"[{stamp}] {self.author_name}{reply_context}: {self.content}"

    def to_content(self, *, include_images: bool = True) -> str | list[ContentPart]:
        """Text-only content, or text plus image parts when the line carries images.

        ``include_images`` is False for an image that the context rules decided to
        collapse; the line still needs a body, so a placeholder marks that an image
        was sent without resending it.
        """
        text = self.content if self.is_bot else self.to_chat_line()
        if not self.attachment_urls:
            return text
        if not include_images:
            return f"{text} {IMAGE_PLACEHOLDER}" if text else IMAGE_PLACEHOLDER
        parts: list[ContentPart] = [{"type": "text", "text": text}]
        parts.extend({"type": "image_url", "image_url": {"url": url}} for url in self.attachment_urls)
        return parts


@dataclass(slots=True)
class GuildChatbotState:
    guild_id: int
    channel_id: int = 0
    trigger_names: list[str] = field(default_factory=list[str])
    chime_words: dict[str, int] = field(default_factory=dict[str, int])
    is_enabled: bool = True
    require_opt_in: bool = False
