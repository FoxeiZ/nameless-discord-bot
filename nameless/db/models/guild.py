"""Guild persistence."""

from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseModel

if TYPE_CHECKING:
    from nameless.db.models.chatbot import ChatbotSettings
    from nameless.db.models.crossover import CrossChatConnection, CrossChatRoom
    from nameless.db.models.music import PlayerSettings


class Guild(BaseModel, table=True):
    """A Discord guild and the per-guild settings attached to it."""

    HoneypotChannelId: int = Field(default=0, nullable=False)

    HostedChats: list["CrossChatRoom"] = Relationship(back_populates="Guild")
    ConnectedChats: list["CrossChatConnection"] = Relationship(back_populates="Guild")
    PlayerSettings: Optional["PlayerSettings"] = Relationship(
        back_populates="Guild", sa_relationship_kwargs={"uselist": False}
    )
    ChatbotSettings: Optional["ChatbotSettings"] = Relationship(
        back_populates="Guild", sa_relationship_kwargs={"uselist": False}
    )
