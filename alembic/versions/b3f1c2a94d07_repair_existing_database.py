"""repair existing database: add missing indexes, drop orphan table

The baseline revision describes the full schema, so a fresh database is correct
immediately. A database created before the baseline is missing the indexes that
``create_all`` could not add to existing tables, and still carries a
``usersettings`` table left over from the Prisma era.

Revision ID: b3f1c2a94d07
Revises: 8cc23889a4b4
Create Date: 2026-11-12 18:40:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "b3f1c2a94d07"
down_revision: str | Sequence[str] | None = "8cc23889a4b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# indexes declared on the models that pre-existing tables do not have
MISSING_INDEXES: list[tuple[str, str, list[str]]] = [
    ("crosschatmessage", "ix_crosschatmessage_ClonedMessageId", ["ClonedMessageId"]),
    ("crosschatmessage", "ix_crosschatmessage_ConnectionId", ["ConnectionId"]),
    ("crosschatmessage", "ix_crosschatmessage_OriginMessageId", ["OriginMessageId"]),
    ("crosschatconnection", "ix_crosschatconnection_RoomId", ["RoomId"]),
    ("crosschatconnection", "ix_crosschatconnection_SourceChannelId", ["SourceChannelId"]),
    ("crosschatconnection", "ix_crosschatconnection_SourceGuildId", ["SourceGuildId"]),
    ("chatbotsettings", "ix_chatbotsettings_GuildId", ["GuildId"]),
]

# tables that exist in older databases but have no model any more
ORPHAN_TABLES: list[str] = ["usersettings"]


def _existing_indexes(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {index["name"] for index in inspector.get_indexes(table)}


def _table_names() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return set(inspector.get_table_names())


def upgrade() -> None:
    """Repair an existing database. Each step is skipped when already applied."""
    tables = _table_names()

    for table, index_name, columns in MISSING_INDEXES:
        if table not in tables:
            continue
        if index_name in _existing_indexes(table):
            continue
        op.create_index(index_name, table, columns, unique=False)

    for table in ORPHAN_TABLES:
        if table in tables:
            op.drop_table(table)


def downgrade() -> None:
    """Reverse the repair.

    The dropped table is intentionally not recreated: its original shape came from
    a Prisma schema that no longer exists in the repository, so inventing one here
    would be fabricating a migration history that never happened.
    """
    for table, index_name, _ in reversed(MISSING_INDEXES):
        if index_name in _existing_indexes(table):
            op.drop_index(index_name, table_name=table)
