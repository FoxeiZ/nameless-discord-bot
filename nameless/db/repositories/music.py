"""Music player repository."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import select

from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    VALID_SPONSORBLOCK_MODES,
    serialize_sponsorblock_categories,
)
from nameless.db.models.music import PlayerSettings
from nameless.db.repositories.base import BaseRepository
from nameless.db.repositories.guild import GuildRepository

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.ext.asyncio import AsyncSession


class PlayerSettingsRepository(BaseRepository[PlayerSettings]):
    """Guild-level persistence for music player settings."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, PlayerSettings)

    @staticmethod
    def _validate_volume(volume: int) -> None:
        if not 0 <= volume <= 500:
            raise ValueError(f"default_volume must be between 0 and 500, got {volume}")

    @staticmethod
    def _validate_sponsorblock_mode(mode: str) -> str:
        normalized = mode.strip().lower()
        if normalized not in VALID_SPONSORBLOCK_MODES:
            valid = ", ".join(VALID_SPONSORBLOCK_MODES)
            raise ValueError(f"sponsorblock_mode must be one of {valid}, got {mode!r}")
        return normalized

    async def get_by_guild_id(self, guild_id: int) -> PlayerSettings | None:
        """Return persisted settings for a guild, if present."""
        stmt = select(PlayerSettings).where(PlayerSettings.GuildId == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_or_create_settings(
        self,
        guild_id: int,
        *,
        default_volume: int = 100,
        default_eq_preset: str | None = None,
        auto_pause: bool = True,
        autoplay: bool = True,
        sponsorblock_mode: str = DEFAULT_SPONSORBLOCK_MODE,
        sponsorblock_categories: str | None = None,
    ) -> PlayerSettings:
        """Return settings for a guild, creating default settings if absent."""
        settings = await self.get_by_guild_id(guild_id)
        if settings is not None:
            return settings

        self._validate_volume(default_volume)
        validated_mode = self._validate_sponsorblock_mode(sponsorblock_mode)
        await GuildRepository(self.session).get_or_create(guild_id)
        settings = PlayerSettings(
            GuildId=guild_id,
            default_volume=default_volume,
            default_eq_preset=default_eq_preset,
            auto_pause=auto_pause,
            autoplay=autoplay,
            sponsorblock_mode=validated_mode,
            sponsorblock_categories=sponsorblock_categories,
        )
        return await self.create(settings)

    async def _commit_and_refresh(self, settings: PlayerSettings) -> PlayerSettings:
        self.session.add(settings)
        await self.session.commit()
        await self.session.refresh(settings)
        return settings

    async def set_default_volume(self, guild_id: int, volume: int) -> PlayerSettings:
        """Persist the guild's default playback volume."""
        self._validate_volume(volume)
        settings = await self.get_or_create_settings(guild_id)
        settings.default_volume = volume
        return await self._commit_and_refresh(settings)

    async def set_default_eq_preset(self, guild_id: int, preset: str | None) -> PlayerSettings:
        """Persist the guild's default equalizer/filter preset name."""
        settings = await self.get_or_create_settings(guild_id)
        settings.default_eq_preset = preset
        return await self._commit_and_refresh(settings)

    async def set_auto_pause(self, guild_id: int, enabled: bool) -> PlayerSettings:
        """Persist whether the player auto-pauses when the voice channel empties."""
        settings = await self.get_or_create_settings(guild_id)
        settings.auto_pause = enabled
        return await self._commit_and_refresh(settings)

    async def set_autoplay(self, guild_id: int, enabled: bool) -> PlayerSettings:
        """Persist whether autoplay is enabled by default for the guild."""
        settings = await self.get_or_create_settings(guild_id)
        settings.autoplay = enabled
        return await self._commit_and_refresh(settings)

    async def set_sponsorblock(
        self,
        guild_id: int,
        mode: str,
        categories: Iterable[str] | None = None,
    ) -> PlayerSettings:
        """Persist the guild's SponsorBlock mode and optional custom categories."""
        validated_mode = self._validate_sponsorblock_mode(mode)
        settings = await self.get_or_create_settings(guild_id)
        settings.sponsorblock_mode = validated_mode
        if categories is not None:
            serialized = serialize_sponsorblock_categories(categories)
            settings.sponsorblock_categories = serialized or None
        return await self._commit_and_refresh(settings)

    async def delete_by_guild_id(self, guild_id: int) -> bool:
        """Delete persisted settings for a guild. Returns whether a row existed."""
        settings = await self.get_by_guild_id(guild_id)
        if settings is None or settings.Id is None:
            return False
        return await self.delete(settings.Id)
