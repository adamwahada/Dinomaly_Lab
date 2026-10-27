"""Jobs run by the runner service.

The runner that claimed a job, when it last reported that the worker process is alive, and how the process ended.
All nullable: jobs run as child processes of the backend (and every older row) leave them empty.

Revision ID: 0011
Revises: 0010
Create Date: 2026-10-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TABLES = ("training_jobs", "evaluation_jobs")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("runner_id", sa.Text()))
        op.add_column(table, sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
        op.add_column(table, sa.Column("exit_code", sa.Integer()))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "exit_code")
        op.drop_column(table, "heartbeat_at")
        op.drop_column(table, "runner_id")
