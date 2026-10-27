"""Clients and projects; jobs and session tags gain a project.

- clients, projects: new. A project belongs to exactly one client; names and
  folder slugs are unique regardless of case (per client for projects).
- training_jobs, evaluation_jobs, session_tags: project_id (nullable here).

The `created_by` columns were added to this revision after it was first applied on
the production server; revision 0008 adds them there (and only there).

Existing rows have to be assigned to a project before revision 0007 makes project_id required.

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-23
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

ASSET_TABLES = ("training_jobs", "evaluation_jobs", "session_tags")


def _record_columns() -> list[sa.Column]:
    return [
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    ]


def upgrade() -> None:
    op.create_table(
        "clients",
        sa.Column("id", sa.Integer(), primary_key=True),
        *_record_columns(),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_clients_status"),
    )
    op.create_index("clients_name_lower", "clients", [sa.text("lower(name)")], unique=True)
    op.create_index("clients_slug_lower", "clients", [sa.text("lower(slug)")], unique=True)
    op.create_table(
        "projects",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("client_id", sa.Integer(), sa.ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False),
        *_record_columns(),
        sa.CheckConstraint("status IN ('active', 'archived')", name="ck_projects_status"),
    )
    op.create_index("ix_projects_client_id", "projects", ["client_id"])
    op.create_index("projects_client_name_lower", "projects", ["client_id", sa.text("lower(name)")], unique=True)
    op.create_index("projects_client_slug_lower", "projects", ["client_id", sa.text("lower(slug)")], unique=True)
    for table in ASSET_TABLES:
        op.add_column(table, sa.Column(
            "project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="RESTRICT", name=f"fk_{table}_project_id"),
        ))
        op.create_index(f"ix_{table}_project_id", table, ["project_id"])


def downgrade() -> None:
    for table in ASSET_TABLES:
        op.drop_index(f"ix_{table}_project_id", table_name=table)
        op.drop_column(table, "project_id")
    op.drop_table("projects")
    op.drop_table("clients")
