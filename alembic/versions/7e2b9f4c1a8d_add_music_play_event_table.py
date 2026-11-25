"""add music play event table

Revision ID: 7e2b9f4c1a8d
Revises: 4c8f1a2d9b6e
Create Date: 2026-11-25 16:30:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "7e2b9f4c1a8d"
down_revision: str | Sequence[str] | None = "4c8f1a2d9b6e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "musicplayevent",
        sa.Column("Id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("track_title", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("track_author", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("track_identifier", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("source_name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("sponsorblock_saved_ms", sa.Integer(), nullable=False),
        sa.Column("played_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("Id"),
    )
    with op.batch_alter_table("musicplayevent", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_musicplayevent_Id"), ["Id"], unique=False)
        batch_op.create_index(batch_op.f("ix_musicplayevent_guild_id"), ["guild_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_musicplayevent_played_at"), ["played_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_musicplayevent_user_id"), ["user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("musicplayevent", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_musicplayevent_user_id"))
        batch_op.drop_index(batch_op.f("ix_musicplayevent_played_at"))
        batch_op.drop_index(batch_op.f("ix_musicplayevent_guild_id"))
        batch_op.drop_index(batch_op.f("ix_musicplayevent_Id"))

    op.drop_table("musicplayevent")
