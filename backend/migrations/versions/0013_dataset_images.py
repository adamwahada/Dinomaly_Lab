from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dataset_trash",
        sa.Column("id", sa.String(16), primary_key=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dataset", sa.String(255), nullable=False),
        sa.Column("category", sa.String(255)),
        sa.Column("kind", sa.String(8), nullable=False, server_default="image"),
        sa.Column("image_name", sa.String(255), nullable=False),
        sa.Column("from_group", sa.String(32), nullable=False),
        sa.Column("mask_name", sa.String(255)),
        sa.Column("bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("state", sa.String(8), nullable=False, server_default="in_box"),
        sa.Column("trashed_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("trashed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("state IN ('in_box', 'restored', 'wiped')", name="ck_dataset_trash_state"),
        sa.CheckConstraint("kind IN ('image', 'mask')", name="ck_dataset_trash_kind"),
    )
    op.create_index("dataset_trash_box", "dataset_trash", ["project_id", "dataset", "state"])
    op.create_table(
        "dataset_image_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.Integer(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dataset", sa.String(255), nullable=False),
        sa.Column("category", sa.String(255)),
        sa.Column("image_name", sa.String(255), nullable=False),
        sa.Column("action", sa.String(12), nullable=False),
        sa.Column("from_group", sa.String(32)),
        sa.Column("to_group", sa.String(32)),
        sa.Column("mask_note", sa.String(160)),
        sa.Column("trash_id", sa.String(16)),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("action IN ('moved', 'deleted', 'restored', 'purged')", name="ck_dataset_image_events_action"),
    )
    op.create_index("dataset_image_events_dataset", "dataset_image_events", ["project_id", "dataset", "created_at"])


def downgrade() -> None:
    op.drop_index("dataset_image_events_dataset", table_name="dataset_image_events")
    op.drop_table("dataset_image_events")
    op.drop_index("dataset_trash_box", table_name="dataset_trash")
    op.drop_table("dataset_trash")
