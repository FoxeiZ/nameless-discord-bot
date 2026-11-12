"""Chatbot persistence."""

from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class ChatbotSettings(BaseUUIDModel, table=True):
    """Per-guild chatbot channel and trigger configuration."""

    GuildId: int = Field(foreign_key="guild.Id", unique=True, index=True)
    ChannelId: int = Field(default=0, nullable=False)
    TriggerNames: str = Field(default="nameless", nullable=False)
    IsEnabled: bool = Field(default=True, nullable=False)

    Guild: Optional["Guild"] = Relationship(back_populates="ChatbotSettings")
