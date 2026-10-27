"""Every job and session tag belongs to a project.

Refuses to run while rows have no project: assign them first. Session tags are keyed by project
and experiment folder name, since two projects may have folders of the same name.

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

ASSET_TABLES = ("training_jobs", "evaluation_jobs", "session_tags")


def upgrade() -> None:
    connection = op.get_bind()
    missing = {
        table: connection.execute(sa.text(f"SELECT count(*) FROM {table} WHERE project_id IS NULL")).scalar_one()
        for table in ASSET_TABLES
    }
    missing = {table: count for table, count in missing.items() if count}
    if missing:
        raise RuntimeError(
            "Rows without a project: " + ", ".join(f"{table} {count}" for table, count in missing.items())
            + ". Assign them to a project before upgrading to 0007."
        )
    for table in ASSET_TABLES:
        op.alter_column(table, "project_id", nullable=False)
    op.drop_constraint("session_tags_pkey", "session_tags", type_="primary")
    op.create_primary_key("session_tags_pkey", "session_tags", ["project_id", "experiment_name"])


def downgrade() -> None:
    connection = op.get_bind()
    duplicated = connection.execute(sa.text(
        "SELECT count(*) FROM (SELECT experiment_name FROM session_tags GROUP BY experiment_name"
        " HAVING count(*) > 1) AS names"
    )).scalar_one()
    if duplicated:
        raise RuntimeError("Two projects tag sessions of the same name; cannot go back to name-only tags.")
    op.drop_constraint("session_tags_pkey", "session_tags", type_="primary")
    op.create_primary_key("session_tags_pkey", "session_tags", ["experiment_name"])
    for table in ASSET_TABLES:
        op.alter_column(table, "project_id", nullable=True)
