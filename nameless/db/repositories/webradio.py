"""WebRadio settings repository."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlmodel import col, select

from nameless.db.models.webradio import WebRadioSettings, generate_listen_token
from nameless.db.repositories.base import BaseRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class WebRadioRepository(BaseRepository[WebRadioSettings]):
    """Guild-level persistence for WebRadio streaming tokens and state."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, WebRadioSettings)

    async def _commit_and_refresh(self, settings: WebRadioSettings) -> WebRadioSettings:
        self.session.add(settings)
        await self.session.commit()
        await self.session.refresh(settings)
        return settings

    async def get_by_guild_id(self, guild_id: int) -> WebRadioSettings | None:
        """Return persisted WebRadio settings for a guild, if present."""
        stmt = select(WebRadioSettings).where(WebRadioSettings.guild_id == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_or_create_settings(self, guild_id: int, *, enabled: bool = False) -> WebRadioSettings:
        """Return settings for a guild, creating them with a fresh token if absent."""
        settings = await self.get_by_guild_id(guild_id)
        if settings is not None:
            return settings

        settings = WebRadioSettings(
            guild_id=guild_id,
            enabled=enabled,
            listen_token=generate_listen_token(),
            updated_at=datetime.now(UTC),
        )
        return await self.create(settings)

    async def set_enabled(self, guild_id: int, enabled: bool) -> WebRadioSettings:
        """Enable or disable WebRadio for a guild, preserving its existing listen token."""
        settings = await self.get_by_guild_id(guild_id)
        if settings is None:
            settings = WebRadioSettings(
                guild_id=guild_id,
                enabled=enabled,
                listen_token=generate_listen_token(),
                updated_at=datetime.now(UTC),
            )
            return await self.create(settings)

        settings.enabled = enabled
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def rotate_token(self, guild_id: int) -> WebRadioSettings:
        """Replace the guild listen token with a newly generated secret token."""
        settings = await self.get_or_create_settings(guild_id)
        settings.listen_token = generate_listen_token()
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def list_enabled(self) -> list[WebRadioSettings]:
        """Return all guild settings rows with WebRadio currently enabled."""
        stmt = select(WebRadioSettings).where(col(WebRadioSettings.enabled).is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
