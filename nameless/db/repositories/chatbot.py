"""Chatbot repository."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import sqlalchemy as sa
from sqlmodel import col, func, select

from nameless.db.models.chatbot import ChatbotMessage, ChatbotSettings, ChatbotUserPrivacy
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

    async def set_require_opt_in(self, guild_id: int, require_opt_in: bool) -> ChatbotSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.RequireOptIn = require_opt_in
        return await self._commit_and_refresh(settings)

    async def set_chime_words(self, guild_id: int, chime_words: dict[str, int]) -> ChatbotSettings:
        settings = await self.get_or_create_settings(guild_id)
        settings.ChimeWords = json.dumps(chime_words, ensure_ascii=False, sort_keys=True)
        return await self._commit_and_refresh(settings)


class ChatbotUserPrivacyRepository(BaseRepository[ChatbotUserPrivacy]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ChatbotUserPrivacy)

    async def get_by_user_id(self, user_id: int) -> ChatbotUserPrivacy | None:
        return await self.get_by_id(user_id)

    async def set_user_opt_in(self, user_id: int, is_opted_in: bool) -> ChatbotUserPrivacy:
        privacy = await self.get_by_id(user_id)
        if privacy is None:
            privacy = ChatbotUserPrivacy(Id=user_id, IsOptedIn=is_opted_in)
            await self.create(privacy)
        else:
            privacy.IsOptedIn = is_opted_in
            self.session.add(privacy)
            await self.session.commit()
            await self.session.refresh(privacy)
        return privacy

    async def reset_user_privacy(self, user_id: int) -> bool:
        return await self.delete(user_id)


class ChatbotMessageRepository(BaseRepository[ChatbotMessage]):
    """Persisted chat lines that survive a restart."""

    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, ChatbotMessage)

    async def add(self, message: ChatbotMessage) -> ChatbotMessage:
        """Insert a message, skipping one whose id is already stored."""
        if message.Id is None:
            # every stored line is keyed by its Discord message id, so a missing one is a
            # caller bug rather than a row the database may number itself
            raise ValueError("chatbot message must carry its Discord message id")
        existing = await self.get_by_id(message.Id)
        if existing is not None:
            return existing
        return await self.create(message)

    async def get_recent(self, channel_id: int, limit: int) -> list[ChatbotMessage]:
        """Return the newest ``limit`` messages for a channel, oldest first."""
        stmt = (
            select(ChatbotMessage)
            .where(col(ChatbotMessage.ChannelId) == channel_id)
            .order_by(col(ChatbotMessage.Id).desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        rows = list(result.scalars().all())
        rows.reverse()
        return rows

    async def count_channel(self, channel_id: int) -> int:
        """Return the number of stored messages for a channel."""
        stmt = select(func.count()).select_from(ChatbotMessage).where(col(ChatbotMessage.ChannelId) == channel_id)
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def prune(self, channel_id: int, keep: int) -> None:
        """Delete all but the newest ``keep`` messages for a channel."""
        keep_stmt = (
            select(ChatbotMessage.Id)
            .where(col(ChatbotMessage.ChannelId) == channel_id)
            .order_by(col(ChatbotMessage.Id).desc())
            .limit(keep)
        )
        keep_result = await self.session.execute(keep_stmt)
        keep_ids = list(keep_result.scalars().all())

        stmt = sa.delete(ChatbotMessage).where(col(ChatbotMessage.ChannelId) == channel_id)
        if keep_ids:
            stmt = stmt.where(col(ChatbotMessage.Id).not_in(keep_ids))
        await self.session.execute(stmt)
        await self.session.commit()

    async def clear_channel(self, channel_id: int) -> int:
        """Delete every stored message for a channel. Returns the rows removed."""
        stmt = sa.delete(ChatbotMessage).where(col(ChatbotMessage.ChannelId) == channel_id)
        result = await self.session.execute(stmt)
        await self.session.commit()
        return cast("sa.CursorResult[Any]", result).rowcount

    async def clear_user(self, user_id: int) -> int:
        """Delete every stored message authored by a user. Returns the rows removed."""
        stmt = sa.delete(ChatbotMessage).where(col(ChatbotMessage.AuthorId) == user_id)
        result = await self.session.execute(stmt)
        await self.session.commit()
        return cast("sa.CursorResult[Any]", result).rowcount

    async def clear_all(self) -> int:
        """Delete every stored message. Returns the rows removed."""
        stmt = sa.delete(ChatbotMessage)
        result = await self.session.execute(stmt)
        await self.session.commit()
        return cast("sa.CursorResult[Any]", result).rowcount

    async def update_attachments(self, message_id: int, urls: list[str]) -> bool:
        """Record image urls found after the message was stored. Returns whether it changed."""
        message = await self.get_by_id(message_id)
        if message is None:
            return False
        joined = "\n".join(urls)
        if message.AttachmentUrls == joined:
            return False
        message.AttachmentUrls = joined
        self.session.add(message)
        await self.session.commit()
        return True
