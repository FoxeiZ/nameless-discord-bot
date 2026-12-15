"""Music player persistence."""

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseModel, BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class PlayerSettings(BaseUUIDModel, table=True):
    """Persisted player state for a guild."""

    GuildId: int = Field(foreign_key="guild.Id", unique=True)
    default_volume: int = Field(default=100, nullable=False)
    default_eq_preset: str | None = Field(default=None)
    auto_pause: bool = Field(default=True, nullable=False)
    auto_disconnect: bool = Field(default=True, nullable=False)
    autoplay: bool = Field(default=True, nullable=False)
    sponsorblock_mode: str = Field(default="music", nullable=False)
    sponsorblock_categories: str | None = Field(default=None)

    Guild: Optional["Guild"] = Relationship(back_populates="PlayerSettings")


class MusicPlayEvent(BaseModel, table=True):
    """Lightweight playback history record for guild and personal music statistics."""

    guild_id: int = Field(index=True, nullable=False)
    user_id: int | None = Field(default=None, index=True)
    track_title: str = Field(default="Unknown", nullable=False)
    track_author: str = Field(default="Unknown", nullable=False)
    track_identifier: str = Field(default="", nullable=False)
    source_name: str = Field(default="unknown", nullable=False)
    duration_ms: int = Field(default=0, nullable=False)
    sponsorblock_saved_ms: int = Field(default=0, nullable=False)
    played_at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True, nullable=False)


class PersistedPlayerSnapshot(BaseModel, table=True):
    """Serialized playback snapshot for recovering active sessions across bot restarts."""

    guild_id: int = Field(index=True, unique=True, nullable=False)
    channel_id: int = Field(nullable=False)
    trigger_channel_id: int | None = Field(default=None)
    payload_json: str = Field(nullable=False)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True, nullable=False)
