"""add chatbot user privacy and require opt-in

Revision ID: b52870798935
Revises: b3f1c2a94d07
Create Date: 2026-11-13 22:34:51.758404

"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "b52870798935"
down_revision: str | Sequence[str] | None = "b3f1c2a94d07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "chatbotuserprivacy",
        sa.Column("Id", sa.Integer(), nullable=False),
        sa.Column("IsOptedIn", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("Id"),
    )
    with op.batch_alter_table("chatbotuserprivacy", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_chatbotuserprivacy_Id"), ["Id"], unique=False)

    with op.batch_alter_table("chatbotsettings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("RequireOptIn", sa.Boolean(), server_default=sa.text("0"), nullable=False))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("chatbotsettings", schema=None) as batch_op:
        batch_op.drop_column("RequireOptIn")

    with op.batch_alter_table("chatbotuserprivacy", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_chatbotuserprivacy_Id"))

    op.drop_table("chatbotuserprivacy")
