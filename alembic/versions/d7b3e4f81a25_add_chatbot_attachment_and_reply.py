"""add chatbot attachment urls and reply target

Revision ID: d7b3e4f81a25
Revises: c6a1f0d92e44
Create Date: 2026-11-14 12:00:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "d7b3e4f81a25"
down_revision: str | Sequence[str] | None = "c6a1f0d92e44"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("chatbotmessage", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "AttachmentUrls",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="",
            )
        )
        batch_op.add_column(sa.Column("ReplyToMessageId", sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("chatbotmessage", schema=None) as batch_op:
        batch_op.drop_column("ReplyToMessageId")
        batch_op.drop_column("AttachmentUrls")
