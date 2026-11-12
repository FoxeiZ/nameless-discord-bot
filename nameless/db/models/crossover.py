"""Cross-guild chat relay persistence."""

from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class CrossChatRoom(BaseUUIDModel, table=True):
    """A named relay room hosted by a channel."""

    GuildId: int = Field(foreign_key="guild.Id")
    ChannelId: int
    IsPublic: bool = Field(default=True, nullable=False)

    Guild: Optional["Guild"] = Relationship(back_populates="HostedChats")
    CrossChatConnection: list["CrossChatConnection"] = Relationship(back_populates="Room")


class CrossChatConnection(BaseUUIDModel, table=True):
    """A one-way link from a source channel to a target channel within a room."""

    SourceGuildId: int | None = Field(default=None, foreign_key="guild.Id", index=True)
    SourceChannelId: int = Field(index=True)
    TargetGuildId: int
    TargetChannelId: int
    RoomId: str = Field(foreign_key="crosschatroom.UUID", index=True)

    Guild: Optional["Guild"] = Relationship(back_populates="ConnectedChats")
    Room: CrossChatRoom = Relationship(back_populates="CrossChatConnection")
    Messages: list["CrossChatMessage"] = Relationship(back_populates="Connection")


class CrossChatMessage(BaseUUIDModel, table=True):
    """The mapping between an origin message and its relayed copies."""

    ConnectionId: str | None = Field(default=None, foreign_key="crosschatconnection.UUID", index=True)
    OriginMessageId: int = Field(index=True)
    ClonedMessageId: int = Field(index=True)

    Connection: CrossChatConnection | None = Relationship(back_populates="Messages")
