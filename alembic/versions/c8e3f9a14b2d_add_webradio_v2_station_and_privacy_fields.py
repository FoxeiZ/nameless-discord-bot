"""add webradio v2 station and privacy fields

Revision ID: c8e3f9a14b2d
Revises: a4d8e2c1b09f
Create Date: 2026-12-16 05:35:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "c8e3f9a14b2d"
down_revision: str | Sequence[str] | None = "a4d8e2c1b09f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "auto_disconnect",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )

    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "is_public",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "is_discoverable",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "station_status_mode",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=True,
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("webradiosettings", schema=None) as batch_op:
        batch_op.drop_column("station_status_mode")
        batch_op.drop_column("is_discoverable")
        batch_op.drop_column("is_public")

    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.drop_column("auto_disconnect")
