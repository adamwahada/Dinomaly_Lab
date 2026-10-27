"""Session tags.

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "session_tags",
        sa.Column("experiment_name", sa.Text(), primary_key=True),
        sa.Column("tags", JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
        sa.Column("updated_by", JSONB()),
    )


def downgrade() -> None:
    op.drop_table("session_tags")
