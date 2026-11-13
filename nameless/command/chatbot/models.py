from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, TypedDict

__all__ = [
    "CachedMessage",
    "ChatTurn",
    "ContentPart",
    "GuildChatbotState",
    "ImagePart",
    "TextPart",
]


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
    """One role-tagged turn sent to the model; content is text or multimodal parts."""

    role: str
    content: str | list[ContentPart]


@dataclass(slots=True)
class CachedMessage:
    message_id: int
    author_id: int
    author_name: str
    content: str
    timestamp: datetime
    reply_to_name: str | None = None
    is_bot: bool = False
    attachment_urls: list[str] = field(default_factory=list[str])

    def to_chat_line(self) -> str:
        reply_context = f" (replying to {self.reply_to_name})" if self.reply_to_name else ""
        stamp = self.timestamp.astimezone().strftime("%H:%M")
        return f"[{stamp}] {self.author_name}{reply_context}: {self.content}"

    def to_content(self) -> str | list[ContentPart]:
        """Text-only content, or text plus image parts when the line carries images."""
        text = self.content if self.is_bot else self.to_chat_line()
        if not self.attachment_urls:
            return text
        parts: list[ContentPart] = [{"type": "text", "text": text}]
        parts.extend({"type": "image_url", "image_url": {"url": url}} for url in self.attachment_urls)
        return parts


@dataclass(slots=True)
class GuildChatbotState:
    guild_id: int
    channel_id: int = 0
    trigger_names: list[str] = field(default_factory=list[str])
    is_enabled: bool = True
    require_opt_in: bool = False
