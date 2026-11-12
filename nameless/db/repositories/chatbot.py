"""Chatbot repository."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import select

from nameless.db.models.chatbot import ChatbotSettings
from nameless.db.repositories.base import BaseRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class ChatbotSettingsRepository(BaseRepository[ChatbotSettings]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ChatbotSettings)

    async def get_by_guild_id(self, guild_id: int) -> ChatbotSettings | None:
        stmt = select(ChatbotSettings).where(ChatbotSettings.GuildId == guild_id)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_or_create_settings(self, guild_id: int) -> ChatbotSettings:
        settings = await self.get_by_guild_id(guild_id)
        if settings is None:
            settings = ChatbotSettings(GuildId=guild_id)
            await self.create(settings)
        return settings

    async def _commit_and_refresh(self, settings: ChatbotSettings) -> ChatbotSettings:
        self.session.add(settings)
        await self.session.commit()
        await self.session.refresh(settings)
        return settings

    async def set_channel(self, guild_id: int, channel_id: int) -> ChatbotSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.ChannelId = channel_id
        settings.IsEnabled = True
        return await self._commit_and_refresh(settings)

    async def disable_channel(self, guild_id: int) -> ChatbotSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.ChannelId = 0
        settings.IsEnabled = False
        return await self._commit_and_refresh(settings)

    async def set_trigger_names(self, guild_id: int, trigger_names: list[str]) -> ChatbotSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.TriggerNames = ",".join(trigger_names)
        return await self._commit_and_refresh(settings)
