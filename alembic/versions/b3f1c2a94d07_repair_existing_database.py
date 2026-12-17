"""repair existing database: add missing indexes, drop orphan tables

The baseline revision describes the full schema, so a fresh database is correct
immediately. A database created before the baseline is missing the index that
``create_all`` could not add to an existing table, and still carries tables that no
model declares: ``usersettings`` from the Prisma era, and the three ``crosschat*``
tables left behind when the crossover cog was removed.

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
    ("chatbotsettings", "ix_chatbotsettings_GuildId", ["GuildId"]),
]

# tables that exist in older databases but have no model any more.
# children first: crosschatmessage references crosschatconnection, which references
# crosschatroom. SQLite does not enforce foreign keys by default, so the order is not
# required today, but a drop that depends on enforcement being off is a latent trap.
ORPHAN_TABLES: list[str] = [
    "crosschatmessage",
    "crosschatconnection",
    "crosschatroom",
    "usersettings",
]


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

    The dropped tables are intentionally not recreated: ``usersettings`` came from a
    Prisma schema that no longer exists, and the ``crosschat*`` tables belonged to a
    removed cog. Inventing shapes for either would fabricate a migration history that
    never happened.
    """
    for table, index_name, _ in reversed(MISSING_INDEXES):
        if index_name in _existing_indexes(table):
            op.drop_index(index_name, table_name=table)
