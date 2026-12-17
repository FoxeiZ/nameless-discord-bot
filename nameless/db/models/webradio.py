import secrets
from datetime import UTC, datetime

from sqlmodel import Field

from nameless.db.base import BaseModel

VALID_STATION_STATUS_MODES: tuple[str, str] = ("silent", "single_message")
VALID_CONTROL_MODES: tuple[str, str, str] = ("off", "dj", "members")


def generate_listen_token() -> str:
    return secrets.token_urlsafe(24)


class WebRadioSettings(BaseModel, table=True):
    guild_id: int = Field(index=True, unique=True, nullable=False)
    enabled: bool = Field(default=False, nullable=False)
    listen_token: str = Field(default=generate_listen_token, nullable=False)
    is_public: bool = Field(default=False, nullable=False)
    is_discoverable: bool = Field(default=False, nullable=False)
    station_status_mode: str | None = Field(default=None)
    control_mode: str = Field(default="off", nullable=False)
    dj_role_id: int | None = Field(default=None)
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC), index=True, nullable=False)
