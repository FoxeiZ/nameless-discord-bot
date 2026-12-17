"""add sponsorblock columns to player settings

Revision ID: 4c8f1a2d9b6e
Revises: 2a4c6e801b3d
Create Date: 2026-11-25 16:15:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "4c8f1a2d9b6e"
down_revision: str | Sequence[str] | None = "2a4c6e801b3d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "sponsorblock_mode",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default=sa.text("'music'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "sponsorblock_categories",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=True,
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.drop_column("sponsorblock_categories")
        batch_op.drop_column("sponsorblock_mode")
