"""add persisted chatbot messages

Revision ID: c6a1f0d92e44
Revises: b52870798935
Create Date: 2026-11-13 23:10:00.000000

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
import sqlmodel
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "c6a1f0d92e44"
down_revision: str | Sequence[str] | None = "b52870798935"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "chatbotmessage",
        sa.Column("Id", sa.Integer(), nullable=False),
        sa.Column("ChannelId", sa.Integer(), nullable=False),
        sa.Column("GuildId", sa.Integer(), nullable=False),
        sa.Column("AuthorId", sa.Integer(), nullable=False),
        sa.Column("AuthorName", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("Content", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("IsBot", sa.Boolean(), nullable=False),
        sa.Column("ReplyToName", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("Timestamp", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("Id"),
    )
    with op.batch_alter_table("chatbotmessage", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_chatbotmessage_ChannelId"), ["ChannelId"], unique=False)
        batch_op.create_index(batch_op.f("ix_chatbotmessage_GuildId"), ["GuildId"], unique=False)
        batch_op.create_index(batch_op.f("ix_chatbotmessage_Id"), ["Id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("chatbotmessage", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_chatbotmessage_Id"))
        batch_op.drop_index(batch_op.f("ix_chatbotmessage_GuildId"))
        batch_op.drop_index(batch_op.f("ix_chatbotmessage_ChannelId"))

    op.drop_table("chatbotmessage")
