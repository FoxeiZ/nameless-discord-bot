from dataclasses import dataclass, field
from datetime import datetime

__all__ = ["CachedMessage", "GuildChatbotState"]


@dataclass(slots=True)
class CachedMessage:
    message_id: int
    author_id: int
    author_name: str
    content: str
    timestamp: datetime
    reply_to_name: str | None = None
    is_bot: bool = False

    def to_chat_line(self) -> str:
        reply_context = f" (replying to {self.reply_to_name})" if self.reply_to_name else ""
        return f"{self.author_name}{reply_context}: {self.content}"


@dataclass(slots=True)
class GuildChatbotState:
    guild_id: int
    channel_id: int = 0
    trigger_names: list[str] = field(default_factory=list[str])
    is_enabled: bool = True
    require_opt_in: bool = False
