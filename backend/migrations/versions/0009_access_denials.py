"""Per-account access restrictions.

Everybody keeps access to everything; `access_denials` lists, per account, the projects (or whole
clients, when project_id is empty) an administrator has taken away.

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "access_denials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("clients.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE")),
    )
    op.create_index("ix_access_denials_user_id", "access_denials", ["user_id"])
    op.create_index("access_denials_unique", "access_denials",
                    ["user_id", "client_id", sa.text("coalesce(project_id, 0)")], unique=True)


def downgrade() -> None:
    op.drop_table("access_denials")
