"""Music player persistence."""

from typing import TYPE_CHECKING, Optional

from sqlmodel import Field, Relationship

from nameless.db.base import BaseUUIDModel

if TYPE_CHECKING:
    from nameless.db.models.guild import Guild


class PlayerSettings(BaseUUIDModel, table=True):
    """Persisted player state for a guild."""

    GuildId: int = Field(foreign_key="guild.Id", unique=True)

    Guild: Optional["Guild"] = Relationship(back_populates="PlayerSettings")
