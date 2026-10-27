"""Evaluation jobs of two kinds.

`kind` is "evaluation" (metrics on a dataset) or "visualization" (heatmap or box pictures of the test images). Both
run through the same runner, GPU check and stop; only the worker's work differs. Existing rows are evaluations.

Revision ID: 0012
Revises: 0011
Create Date: 2026-10-27
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("evaluation_jobs", sa.Column("kind", sa.String(16), nullable=False, server_default="evaluation"))


def downgrade() -> None:
    op.drop_column("evaluation_jobs", "kind")
