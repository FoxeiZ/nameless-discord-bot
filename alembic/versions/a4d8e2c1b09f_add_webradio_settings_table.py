"""add webradio settings table

Revision ID: a4d8e2c1b09f
Revises: 9c4a1d2e8f7b
Create Date: 2026-12-16 00:30:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "a4d8e2c1b09f"
down_revision: str | Sequence[str] | None = "9c4a1d2e8f7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "webradiosettings",
        sa.Column("Id", sa.Integer(), nullable=False),
        sa.Column("guild_id", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("listen_token", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("Id"),
    )
    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_webradiosettings_Id"), ["Id"], unique=False)
        batch_op.create_index(batch_op.f("ix_webradiosettings_guild_id"), ["guild_id"], unique=True)
        batch_op.create_index(batch_op.f("ix_webradiosettings_updated_at"), ["updated_at"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_webradiosettings_updated_at"))
        batch_op.drop_index(batch_op.f("ix_webradiosettings_guild_id"))
        batch_op.drop_index(batch_op.f("ix_webradiosettings_Id"))

    op.drop_table("webradiosettings")
