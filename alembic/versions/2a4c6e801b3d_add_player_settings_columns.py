"""add player settings columns

Revision ID: 2a4c6e801b3d
Revises: f1a2b3c4d5e6
Create Date: 2026-11-25 05:35:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "2a4c6e801b3d"
down_revision: str | Sequence[str] | None = "f1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "default_volume",
                sa.Integer(),
                nullable=False,
                server_default=sa.text("100"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "default_eq_preset",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "auto_pause",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "autoplay",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.drop_column("autoplay")
        batch_op.drop_column("auto_pause")
        batch_op.drop_column("default_eq_preset")
        batch_op.drop_column("default_volume")
