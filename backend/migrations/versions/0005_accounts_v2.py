"""Accounts v2: e-mail login, temporary passwords, soft delete, revocable sessions.

- users: e-mail login, display name, single-string password hash, is_active,
  must_change_password, created_by, last_login_at, deleted_at.
- login_sessions: recreated with keyed token hashes and device details;
  existing sessions are dropped (everyone signs in again once).
- login_failures and app_settings: new.

Existing passwords keep working: the stored scrypt salt and key are only
rewritten into the "scrypt$N$r$p$salt$hash" form.

Revision ID: 0005
Revises: 0004
Create Date: 2026-10-22
"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

# The administrator account created before e-mail logins keeps its password;
# its login becomes this e-mail (decision of 2026-10-22).
ADMIN_USERNAME = "dinomaly-admin"
# Set DINOMALY_LEGACY_ADMIN_EMAIL when upgrading a database that still has the old `dinomaly-admin` account.
ADMIN_EMAIL = os.environ.get("DINOMALY_LEGACY_ADMIN_EMAIL", "admin@example.com")
# The parameters every hash stored before this revision was made with.
LEGACY_SCRYPT = "scrypt$32768$8$1$"


def _create_login_sessions() -> None:
    op.create_table(
        "login_sessions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("persistent", sa.Boolean(), nullable=False),
        sa.Column("user_agent", sa.String(300)),
        sa.Column("ip", sa.String(64)),
    )
    op.create_index("ix_login_sessions_user_id", "login_sessions", ["user_id"])
    op.create_index("ix_login_sessions_expires_at", "login_sessions", ["expires_at"])


def upgrade() -> None:
    op.add_column("users", sa.Column("email", sa.String(254)))
    op.add_column("users", sa.Column("name", sa.String(120)))
    op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("users", sa.Column("must_change_password", sa.Boolean(), nullable=False,
                                     server_default=sa.false()))
    op.add_column("users", sa.Column("created_by", sa.Integer()))
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True)))
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.execute(sa.text(
        "UPDATE users SET"
        " email = CASE"
        "   WHEN lower(username) = :admin THEN :admin_email"
        "   WHEN position('@' in username) > 0 THEN lower(username)"
        "   ELSE lower(username) || '@local' END,"
        " name = coalesce(nullif(trim(full_name), ''), username),"
        " is_active = NOT disabled,"
        " password_hash = :legacy || password_salt || '$' || password_hash"
    ).bindparams(admin=ADMIN_USERNAME, admin_email=ADMIN_EMAIL, legacy=LEGACY_SCRYPT))
    op.alter_column("users", "email", nullable=False)
    op.alter_column("users", "name", nullable=False)
    op.alter_column("users", "is_active", server_default=None)
    op.alter_column("users", "must_change_password", server_default=None)
    op.drop_index("users_username_lower", table_name="users")
    for column in ("username", "full_name", "password_salt", "disabled"):
        op.drop_column("users", column)
    op.create_unique_constraint("users_email_key", "users", ["email"])
    op.create_check_constraint("ck_users_email_lower", "users", "email = lower(email)")
    op.create_foreign_key("users_created_by_fkey", "users", "users", ["created_by"], ["id"], ondelete="SET NULL")
    op.create_index("users_name_lower", "users", [sa.text("lower(name)")], unique=True,
                    postgresql_where=sa.text("deleted_at IS NULL"))

    op.drop_table("login_sessions")
    _create_login_sessions()

    op.create_table(
        "login_failures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(400), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_login_failures_key", "login_failures", ["key"])
    op.create_index("ix_login_failures_at", "login_failures", ["at"])
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", postgresql.JSONB()),
    )


def downgrade() -> None:
    """Back to 0004. Sessions are dropped again; temporary-password flags,
    last logins and the account-creation switch are lost; deleted accounts
    come back disabled; only hashes made with the legacy parameters verify."""
    op.drop_table("app_settings")
    op.drop_table("login_failures")
    op.drop_table("login_sessions")
    op.create_table(
        "login_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_login_sessions_user_id", "login_sessions", ["user_id"])
    op.create_index("ix_login_sessions_expires_at", "login_sessions", ["expires_at"])

    op.add_column("users", sa.Column("username", sa.String(64)))
    op.add_column("users", sa.Column("full_name", sa.String(120)))
    op.add_column("users", sa.Column("password_salt", sa.Text()))
    op.add_column("users", sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute(sa.text(
        "UPDATE users SET"
        " username = CASE WHEN email = :admin_email THEN :admin"
        "   ELSE left(split_part(email, '@', 1), 64) END,"
        " full_name = name,"
        " password_salt = split_part(password_hash, '$', 5),"
        " password_hash = split_part(password_hash, '$', 6),"
        " disabled = (NOT is_active) OR deleted_at IS NOT NULL"
    ).bindparams(admin=ADMIN_USERNAME, admin_email=ADMIN_EMAIL))
    for column in ("username", "full_name", "password_salt"):
        op.alter_column("users", column, nullable=False)
    op.alter_column("users", "disabled", server_default=None)
    op.drop_index("users_name_lower", table_name="users")
    op.drop_constraint("users_created_by_fkey", "users", type_="foreignkey")
    op.drop_constraint("ck_users_email_lower", "users", type_="check")
    op.drop_constraint("users_email_key", "users", type_="unique")
    for column in ("email", "name", "is_active", "must_change_password", "created_by", "last_login_at",
                   "deleted_at"):
        op.drop_column("users", column)
    op.create_index("users_username_lower", "users", [sa.text("lower(username)")], unique=True)
