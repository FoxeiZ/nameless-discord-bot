from typing import Optional

from sqlmodel import Field, Relationship

from .base import BaseModel, BaseUUIDModel


class Guild(BaseModel, table=True):
    HoneypotChannelId: int = Field(default=0, nullable=False)

    HostedChats: list["CrossChatRoom"] = Relationship(back_populates="Guild")
    ConnectedChats: list["CrossChatConnection"] = Relationship(back_populates="Guild")
    PlayerSettings: Optional["PlayerSettings"] = Relationship(
        back_populates="Guild", sa_relationship_kwargs={"uselist": False}
    )
    ChatbotSettings: Optional["ChatbotSettings"] = Relationship(
        back_populates="Guild", sa_relationship_kwargs={"uselist": False}
    )


class User(BaseModel, table=True):
    MaimaiFriendCode: int = Field(default=0, nullable=False)


class CrossChatRoom(BaseUUIDModel, table=True):
    GuildId: int = Field(foreign_key="guild.Id")
    ChannelId: int
    IsPublic: bool = Field(default=True, nullable=False)

    Guild: Optional["Guild"] = Relationship(back_populates="HostedChats")
    CrossChatConnection: list["CrossChatConnection"] = Relationship(back_populates="Room")


class CrossChatConnection(BaseUUIDModel, table=True):
    SourceGuildId: int | None = Field(default=None, foreign_key="guild.Id", index=True)
    SourceChannelId: int = Field(index=True)
    TargetGuildId: int
    TargetChannelId: int
    RoomId: str = Field(foreign_key="crosschatroom.UUID", index=True)

    Guild: Optional["Guild"] = Relationship(back_populates="ConnectedChats")
    Room: CrossChatRoom = Relationship(back_populates="CrossChatConnection")
    Messages: list["CrossChatMessage"] = Relationship(back_populates="Connection")


class CrossChatMessage(BaseUUIDModel, table=True):
    ConnectionId: str | None = Field(default=None, foreign_key="crosschatconnection.UUID", index=True)
    OriginMessageId: int = Field(index=True)
    ClonedMessageId: int = Field(index=True)

    Connection: CrossChatConnection | None = Relationship(back_populates="Messages")


class PlayerSettings(BaseUUIDModel, table=True):
    GuildId: int = Field(foreign_key="guild.Id", unique=True)

    Guild: Optional["Guild"] = Relationship(back_populates="PlayerSettings")


class ChatbotSettings(BaseUUIDModel, table=True):
    GuildId: int = Field(foreign_key="guild.Id", unique=True, index=True)
    ChannelId: int = Field(default=0, nullable=False)
    TriggerNames: str = Field(default="nameless", nullable=False)
    IsEnabled: bool = Field(default=True, nullable=False)

    Guild: Optional["Guild"] = Relationship(back_populates="ChatbotSettings")
