"""add persisted player snapshot table

Revision ID: 9c4a1d2e8f7b
Revises: 7e2b9f4c1a8d
Create Date: 2026-12-07 06:55:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "9c4a1d2e8f7b"
down_revision: str | Sequence[str] | None = "7e2b9f4c1a8d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "persistedplayersnapshot",
        sa.Column("Id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("trigger_channel_id", sa.Integer(), nullable=True),
        sa.Column("payload_json", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("Id"),
    )
    with op.batch_alter_table("persistedplayersnapshot", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_persistedplayersnapshot_Id"), ["Id"], unique=False)
        batch_op.create_index(batch_op.f("ix_persistedplayersnapshot_guild_id"), ["guild_id"], unique=True)
        batch_op.create_index(batch_op.f("ix_persistedplayersnapshot_updated_at"), ["updated_at"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("persistedplayersnapshot", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_persistedplayersnapshot_updated_at"))
        batch_op.drop_index(batch_op.f("ix_persistedplayersnapshot_guild_id"))
        batch_op.drop_index(batch_op.f("ix_persistedplayersnapshot_Id"))

    op.drop_table("persistedplayersnapshot")
