"""Cross-guild chat relay repositories."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlmodel import select

from nameless.db.models.crossover import CrossChatConnection, CrossChatMessage, CrossChatRoom
from nameless.db.repositories.base import BaseRepository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class CrossChatRoomRepository(BaseRepository[CrossChatRoom]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, CrossChatRoom)

    async def get_by_channel(self, guild_id: int, channel_id: int) -> CrossChatRoom | None:
        stmt = select(CrossChatRoom).where(
            CrossChatRoom.GuildId == guild_id,
            CrossChatRoom.ChannelId == channel_id,
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_by_uuid(self, uuid: str) -> CrossChatRoom | None:
        stmt = select(CrossChatRoom).where(uuid == CrossChatRoom.UUID)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_public_rooms(self) -> list[CrossChatRoom]:
        stmt = select(CrossChatRoom).where(CrossChatRoom.IsPublic == True)  # noqa: E712
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class CrossChatConnectionRepository(BaseRepository[CrossChatConnection]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, CrossChatConnection)

    async def get_by_source(self, guild_id: int, channel_id: int) -> list[CrossChatConnection]:
        stmt = select(CrossChatConnection).where(
            CrossChatConnection.SourceGuildId == guild_id,
            CrossChatConnection.SourceChannelId == channel_id,
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_source_and_target(
        self, source_guild_id: int, source_channel_id: int, target_guild_id: int, target_channel_id: int
    ) -> CrossChatConnection | None:
        stmt = select(CrossChatConnection).where(
            CrossChatConnection.SourceGuildId == source_guild_id,
            CrossChatConnection.SourceChannelId == source_channel_id,
            CrossChatConnection.TargetGuildId == target_guild_id,
            CrossChatConnection.TargetChannelId == target_channel_id,
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_by_room(self, room_id: str) -> list[CrossChatConnection]:
        stmt = select(CrossChatConnection).where(CrossChatConnection.RoomId == room_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_room_and_source(self, room_id: str, guild_id: int, channel_id: int) -> CrossChatConnection | None:
        stmt = select(CrossChatConnection).where(
            CrossChatConnection.RoomId == room_id,
            CrossChatConnection.SourceGuildId == guild_id,
            CrossChatConnection.SourceChannelId == channel_id,
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def _delete_all(self, connections: list[CrossChatConnection], *, commit: bool) -> int:
        count = 0
        for conn in connections:
            if await self.delete(conn.Id, commit=False):
                count += 1
        if commit:
            await self.session.commit()
        return count

    async def delete_by_room(self, room_id: str, *, commit: bool = True) -> int:
        """Delete every connection in a room."""
        return await self._delete_all(await self.get_by_room(room_id), commit=commit)

    async def delete_by_channel_and_room(
        self, guild_id: int, channel_id: int, room_id: str, *, commit: bool = True
    ) -> int:
        """Delete only the connections where this channel is the source or the target."""
        stmt = select(CrossChatConnection).where(
            CrossChatConnection.RoomId == room_id,
            ((CrossChatConnection.SourceGuildId == guild_id) & (CrossChatConnection.SourceChannelId == channel_id))
            | ((CrossChatConnection.TargetGuildId == guild_id) & (CrossChatConnection.TargetChannelId == channel_id)),
        )
        result = await self.session.execute(stmt)
        return await self._delete_all(list(result.scalars().all()), commit=commit)


class CrossChatMessageRepository(BaseRepository[CrossChatMessage]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(session, CrossChatMessage)

    async def get_by_origin_message(self, connection_id: str, origin_message_id: int) -> CrossChatMessage | None:
        stmt = select(CrossChatMessage).where(
            CrossChatMessage.ConnectionId == connection_id,
            CrossChatMessage.OriginMessageId == origin_message_id,
        )
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def get_by_connection(self, connection_id: str) -> list[CrossChatMessage]:
        stmt = select(CrossChatMessage).where(CrossChatMessage.ConnectionId == connection_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
