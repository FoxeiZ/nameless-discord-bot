"""add youtube visitor data to player settings

Revision ID: f5b8c9d0e1a2
Revises: e4a9b7c21d3f
Create Date: 2026-12-16 21:12:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "f5b8c9d0e1a2"
down_revision: str | Sequence[str] | None = "e4a9b7c21d3f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "youtube_visitor_data",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=True,
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("playersettings", schema=None) as batch_op:
        batch_op.drop_column("youtube_visitor_data")
