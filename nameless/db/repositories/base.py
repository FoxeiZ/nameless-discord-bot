"""Shared repository behaviour for every table."""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from sqlmodel import col, func, select

from nameless.db.base import BaseModel
from nameless.db.crud import create, delete, get_by_pk, update

if TYPE_CHECKING:
    from types import TracebackType
    from typing import Any

    from sqlalchemy.ext.asyncio import AsyncSession


class BaseRepository[T: BaseModel]:
    """Generic CRUD over a table whose primary key is ``Id``."""

    def __init__(self, session: AsyncSession, model: type[T]) -> None:
        self.session = session
        self.model = model

    async def create(
        self,
        instance: T,
        *,
        commit: bool = True,
        refresh: bool = True,
    ) -> T:
        """Create a new record."""
        await create(self.session, instance, commit=commit, refresh=refresh)
        return instance

    async def get_by_id(self, pk_id: int) -> T | None:
        """Return the record with this primary key, if it exists."""
        obj = await get_by_pk(self.session, self.model, pk_id, pk_field="Id")
        return obj if obj is not None else None

    async def get_or_create(
        self,
        pk_id: int,
        *,
        commit: bool = True,
        refresh: bool = True,
    ) -> T:
        """Return the record with this primary key, creating a bare one if absent."""
        obj = await self.get_by_id(pk_id)
        if obj is not None:
            return obj

        instance = self.model(Id=pk_id)
        await create(self.session, instance, commit=commit, refresh=refresh)
        return instance

    async def update(
        self,
        pk_id: int,
        data: dict[str, Any],
        *,
        commit: bool = True,
        refresh: bool = True,
    ) -> T | None:
        """Apply ``data`` to the record with this primary key."""
        return await update(
            self.session,
            self.model,
            pk_id,
            data,
            pk_field="Id",
            commit=commit,
            refresh=refresh,
        )

    async def delete(
        self,
        pk_id: int,
        *,
        commit: bool = True,
    ) -> bool:
        """Delete the record with this primary key. Returns whether it existed."""
        return await delete(self.session, self.model, pk_id, pk_field="Id", commit=commit)

    async def exists(self, pk_id: int) -> bool:
        """Whether a record with this primary key exists."""
        obj = await self.get_by_id(pk_id)
        return obj is not None

    async def count(self) -> int:
        """Return the number of rows in the table."""
        stmt = select(func.count()).select_from(self.model)
        result = await self.session.execute(stmt)
        return result.scalar_one()

    async def get_all(self, *, limit: int | None = None, offset: int = 0) -> list[T]:
        """Return rows in primary-key order, paginated."""
        stmt = select(self.model).offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_many_by_ids(self, pk_ids: list[int]) -> list[T]:
        """Return every record whose primary key is in ``pk_ids``."""
        if not pk_ids:
            return []
        stmt = select(self.model).where(col(self.model.Id).in_(pk_ids))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def refresh(self, instance: T) -> T:
        """Reload ``instance`` from the database."""
        await self.session.refresh(instance)
        return instance

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return
