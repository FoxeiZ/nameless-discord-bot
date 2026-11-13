"""Chatbot persistence."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseModel, BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class ChatbotSettings(BaseUUIDModel, table=True):
    """Per-guild chatbot channel and trigger configuration."""

    GuildId: int = Field(foreign_key="guild.Id", unique=True, index=True)
    ChannelId: int = Field(default=0, nullable=False)
    TriggerNames: str = Field(default="nameless", nullable=False)
    IsEnabled: bool = Field(default=True, nullable=False)
    RequireOptIn: bool = Field(default=False, nullable=False)
    ChimeWords: str = Field(default="{}", nullable=False)

    Guild: Optional["Guild"] = Relationship(back_populates="ChatbotSettings")


class ChatbotUserPrivacy(BaseModel, table=True):
    """Per-user privacy preference for chatbot context inclusion."""

    IsOptedIn: bool = Field(default=False, nullable=False)


class ChatbotMessage(BaseModel, table=True):
    """A persisted chat line for chatbot context, keyed by the Discord message id."""

    ChannelId: int = Field(index=True)
    GuildId: int = Field(default=0, nullable=False, index=True)
    AuthorId: int = Field(default=0, nullable=False)
    AuthorName: str = Field(default="", nullable=False)
    Content: str = Field(default="", nullable=False)
    IsBot: bool = Field(default=False, nullable=False)
    ReplyToName: str | None = Field(default=None)
    ReplyToMessageId: int | None = Field(default=None)
    AttachmentUrls: str = Field(default="", nullable=False)
    Timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), nullable=False)
