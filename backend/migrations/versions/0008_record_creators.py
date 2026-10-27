"""Who created each client and project.

Servers that reach 0006 now already have the columns (they are part of 0006); this
revision adds them on servers that applied the first version of 0006.

Clients and projects made before this revision are credited to the account whose e-mail
is in DINOMALY_LEGACY_ADMIN_EMAIL, when it is set and the account exists.

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-23
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# The account that is credited with the clients and projects that exist before this revision (empty: nobody).
ADMIN_EMAIL = os.environ.get("DINOMALY_LEGACY_ADMIN_EMAIL", "")
TABLES = ("clients", "projects")


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in TABLES:
        if any(column["name"] == "created_by" for column in inspector.get_columns(table)):
            continue
        op.add_column(table, sa.Column(
            "created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL", name=f"fk_{table}_created_by"),
        ))
        if ADMIN_EMAIL:
            op.execute(sa.text(
                f"UPDATE {table} SET created_by = (SELECT id FROM users WHERE email = :email AND deleted_at IS NULL)"
                " WHERE created_by IS NULL"
            ).bindparams(email=ADMIN_EMAIL))


def downgrade() -> None:
    # Nothing to undo: the columns belong to 0006 now and go with its tables.
    pass
