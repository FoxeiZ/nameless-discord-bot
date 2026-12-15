"""WebRadio per-guild persistence."""

import secrets
from datetime import UTC, datetime

from sqlmodel import Field

from nameless.db.base import BaseModel


def generate_listen_token() -> str:
    """Generate a URL-safe per-guild WebRadio listen token."""
    return secrets.token_urlsafe(24)


class WebRadioSettings(BaseModel, table=True):
    """Per-guild WebRadio enablement and access token state."""

    guild_id: int = Field(index=True, unique=True, nullable=False)
    enabled: bool = Field(default=False, nullable=False)
    listen_token: str = Field(default_factory=generate_listen_token, nullable=False)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True, nullable=False)
