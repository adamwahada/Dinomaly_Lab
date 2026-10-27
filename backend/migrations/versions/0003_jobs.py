"""Jobs: queue state, training jobs, and evaluation jobs.

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "queue_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("frozen", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("INSERT INTO queue_state (id, frozen, updated_at) VALUES (1, false, now())")
    op.create_table(
        "training_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("position", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", JSONB()),
        sa.Column("requested_checkpoint_name", sa.Text(), nullable=False),
        sa.Column("resolved_checkpoint_name", sa.Text()),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("pid", sa.Integer()),
        sa.Column("experiment_dir", sa.Text()),
        sa.Column("log_path", sa.Text()),
        sa.Column("progress_path", sa.Text()),
        sa.Column("checkpoint_copy", sa.Text()),
        sa.Column("checkpoint_name", sa.Text()),
        sa.Column("checkpoint_saved", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
    )
    op.add_column("queue_state", sa.Column(
        "current_job_id", sa.String(32), sa.ForeignKey("training_jobs.id", ondelete="SET NULL"),
    ))
    op.create_index("ix_training_jobs_status", "training_jobs", ["status"])
    op.create_index("ix_training_jobs_started_at", "training_jobs", ["started_at"])
    op.create_table(
        "evaluation_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("pid", sa.Integer()),
        sa.Column("checkpoint", sa.Text(), nullable=False),
        sa.Column("checkpoint_name", sa.Text(), nullable=False),
        sa.Column("dataset_path", sa.Text(), nullable=False),
        sa.Column("output_dir", sa.Text(), nullable=False),
        sa.Column("log_path", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.Column("metrics", JSONB()),
    )
    op.create_index("ix_evaluation_jobs_status", "evaluation_jobs", ["status"])
    op.create_index("ix_evaluation_jobs_started_at", "evaluation_jobs", ["started_at"])


def downgrade() -> None:
    op.drop_table("evaluation_jobs")
    op.drop_column("queue_state", "current_job_id")
    op.drop_table("training_jobs")
    op.drop_table("queue_state")
