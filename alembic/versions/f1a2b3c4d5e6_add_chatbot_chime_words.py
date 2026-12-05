"""add chatbot chime words

Revision ID: f1a2b3c4d5e6
Revises: d7b3e4f81a25
Create Date: 2026-11-14 15:00:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "f1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "d7b3e4f81a25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("chatbotsettings", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "ChimeWords",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="{}",
            )
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("chatbotsettings", schema=None) as batch_op:
        batch_op.drop_column("ChimeWords")
