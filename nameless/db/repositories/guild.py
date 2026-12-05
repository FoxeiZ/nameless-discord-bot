"""Guild and user repositories."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import select

from nameless.db.models.guild import Guild
from nameless.db.models.user import User
from nameless.db.repositories.base import BaseRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class GuildRepository(BaseRepository[Guild]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, Guild)

    async def has_honeypot(self, guild_id: int) -> bool:
        """Whether this guild has a configured honeypot channel."""
        guild = await self.get_by_id(guild_id)
        return guild is not None and guild.HoneypotChannelId != 0

    async def get_guilds_with_honeypot(self) -> list[Guild]:
        """Every guild with a honeypot channel configured."""
        stmt = select(Guild).where(Guild.HoneypotChannelId != 0)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class UserRepository(BaseRepository[User]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, User)
