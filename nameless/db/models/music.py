"""Music player persistence."""

from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class PlayerSettings(BaseUUIDModel, table=True):
    """Persisted player state for a guild."""

    GuildId: int = Field(foreign_key="guild.Id", unique=True)
    default_volume: int = Field(default=100, nullable=False)
    default_eq_preset: str | None = Field(default=None)
    auto_pause: bool = Field(default=True, nullable=False)
    autoplay: bool = Field(default=True, nullable=False)
    sponsorblock_mode: str = Field(default="music", nullable=False)
    sponsorblock_categories: str | None = Field(default=None)

    Guild: Optional["Guild"] = Relationship(back_populates="PlayerSettings")
