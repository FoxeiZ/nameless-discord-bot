"""add webradio v3 controller fields

Revision ID: e4a9b7c21d3f
Revises: c8e3f9a14b2d
Create Date: 2026-12-16 17:15:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "e4a9b7c21d3f"
down_revision: str | Sequence[str] | None = "c8e3f9a14b2d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "control_mode",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="off",
            )
        )
        batch_op.add_column(
            sa.Column(
                "dj_role_id",
                sa.Integer(),
                nullable=True,
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.drop_column("dj_role_id")
        batch_op.drop_column("control_mode")
