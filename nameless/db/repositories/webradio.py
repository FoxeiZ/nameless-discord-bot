from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlmodel import col, or_, select

from nameless.db.models.webradio import (
    VALID_CONTROL_MODES,
    VALID_STATION_STATUS_MODES,
    WebRadioSettings,
    generate_listen_token,
)
from nameless.db.repositories.base import BaseRepository

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.ext.asyncio import AsyncSession


class WebRadioRepository(BaseRepository[WebRadioSettings]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, WebRadioSettings)

    async def _commit_and_refresh(self, settings: WebRadioSettings) -> WebRadioSettings:
        self.session.add(settings)
        await self.session.commit()
        await self.session.refresh(settings)
        return settings

    async def get_by_guild_id(self, guild_id: int) -> WebRadioSettings | None:
        stmt = select(WebRadioSettings).where(WebRadioSettings.guild_id == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_or_create_settings(self, guild_id: int, *, enabled: bool = False) -> WebRadioSettings:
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

    @staticmethod
    def _validate_station_status_mode(mode: str) -> str:
        normalized = mode.strip().lower()
        if normalized not in VALID_STATION_STATUS_MODES:
            valid = ", ".join(VALID_STATION_STATUS_MODES)
            raise ValueError(f"station_status_mode must be one of {valid}, got {mode!r}")
        return normalized

    async def set_enabled(self, guild_id: int, enabled: bool) -> WebRadioSettings:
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
        if not enabled:
            settings.is_public = False
            settings.is_discoverable = False
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def set_public(self, guild_id: int, is_public: bool) -> WebRadioSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.is_public = is_public
        if not is_public:
            settings.is_discoverable = False
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def set_discoverable(self, guild_id: int, is_discoverable: bool) -> WebRadioSettings:
        settings = await self.get_or_create_settings(guild_id)
        if is_discoverable and (not settings.enabled or not settings.is_public):
            raise ValueError("discoverable requires both enabled and is_public to be true")
        settings.is_discoverable = is_discoverable
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def set_station_status_mode(self, guild_id: int, mode: str | None) -> WebRadioSettings:
        validated: str | None = None
        if mode is not None:
            validated = self._validate_station_status_mode(mode)
        settings = await self.get_or_create_settings(guild_id)
        settings.station_status_mode = validated
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    @staticmethod
    def _validate_control_mode(mode: str) -> str:
        normalized = mode.strip().lower()
        if normalized not in VALID_CONTROL_MODES:
            valid = ", ".join(VALID_CONTROL_MODES)
            raise ValueError(f"control_mode must be one of {valid}, got {mode!r}")
        return normalized

    async def set_control_settings(
        self,
        guild_id: int,
        *,
        control_mode: str | None = None,
        dj_role_id: int | None = None,
        clear_dj_role: bool = False,
    ) -> WebRadioSettings:
        settings = await self.get_or_create_settings(guild_id)
        if control_mode is not None:
            settings.control_mode = self._validate_control_mode(control_mode)
        if clear_dj_role:
            settings.dj_role_id = None
        elif dj_role_id is not None:
            settings.dj_role_id = dj_role_id
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def reset_public_flags(self, guild_id: int) -> WebRadioSettings | None:
        settings = await self.get_by_guild_id(guild_id)
        if settings is None:
            return None
        if not settings.is_public and not settings.is_discoverable:
            return settings
        settings.is_public = False
        settings.is_discoverable = False
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def reset_all_public_flags(self, *, exclude_guild_ids: Iterable[int] = ()) -> int:
        excluded = set(exclude_guild_ids)
        stmt = select(WebRadioSettings).where(
            or_(col(WebRadioSettings.is_public).is_(True), col(WebRadioSettings.is_discoverable).is_(True))
        )
        if excluded:
            stmt = stmt.where(col(WebRadioSettings.guild_id).notin_(excluded))
        result = await self.session.execute(stmt)
        rows = list(result.scalars().all())
        if not rows:
            return 0
        now = datetime.now(UTC)
        for row in rows:
            row.is_public = False
            row.is_discoverable = False
            row.updated_at = now
            self.session.add(row)
        await self.session.commit()
        return len(rows)

    async def rotate_token(self, guild_id: int) -> WebRadioSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.listen_token = generate_listen_token()
        settings.updated_at = datetime.now(UTC)
        return await self._commit_and_refresh(settings)

    async def list_enabled(self) -> list[WebRadioSettings]:
        stmt = select(WebRadioSettings).where(col(WebRadioSettings.enabled).is_(True))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_discoverable(self) -> list[WebRadioSettings]:
        stmt = select(WebRadioSettings).where(
            col(WebRadioSettings.enabled).is_(True),
            col(WebRadioSettings.is_public).is_(True),
            col(WebRadioSettings.is_discoverable).is_(True),
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
