"""PostgreSQL tables owned by the platform. Schema changes go through Alembic."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, func, text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    """An account. The e-mail is the login; `name` is what other people see."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("email = lower(email)", name="ck_users_email_lower"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # "scrypt$N$r$p$salt$hash" (urlsafe base64); see services/passwords.py.
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Set by the administrator (new account, reset): the person must choose a password.
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Soft delete: the row stays so what the person did keeps its author.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# Display names are unique regardless of case among accounts that are not deleted.
Index("users_name_lower", func.lower(User.name), unique=True, postgresql_where=text("deleted_at IS NULL"))


class LoginSession(Base):
    """A sign-in. The browser keeps the token in a cookie; only its keyed hash is stored."""

    __tablename__ = "login_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    # "Keep me logged in": the cookie outlives the browser.
    persistent: Mapped[bool] = mapped_column(Boolean, nullable=False)
    user_agent: Mapped[str | None] = mapped_column(String(300))
    ip: Mapped[str | None] = mapped_column(String(64))


class LoginFailure(Base):
    """A failed sign-in, keyed by "client address|e-mail", for the rate limit."""

    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(400), nullable=False, index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class AppSetting(Base):
    """Settings the administrator changes in the interface (e.g. user_creation_enabled)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[object] = mapped_column(JSONB)


RECORD_STATUSES = ("active", "archived")


class Client(Base):
    """A customer. Its projects own the datasets, checkpoints, experiments and runs.

    `slug` is the client's folder under the data root, fixed at creation.
    Clients are archived, never deleted while they have projects.
    """

    __tablename__ = "clients"
    __table_args__ = (CheckConstraint("status IN ('active', 'archived')", name="ck_clients_status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Free-form details kept for later (e.g. references to documents).
    meta: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)

    creator: Mapped["User | None"] = relationship(lazy="joined", foreign_keys=[created_by])


Index("clients_name_lower", func.lower(Client.name), unique=True)
Index("clients_slug_lower", func.lower(Client.slug), unique=True)


class Project(Base):
    """A client's project: the ownership boundary of datasets, checkpoints, experiments and runs.

    `slug` is the project's folder under its client's folder, fixed at creation.
    """

    __tablename__ = "projects"
    __table_args__ = (CheckConstraint("status IN ('active', 'archived')", name="ck_projects_status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    meta: Mapped[dict] = mapped_column("metadata", JSONB, nullable=False, default=dict)

    client: Mapped[Client] = relationship(lazy="joined")
    creator: Mapped["User | None"] = relationship(lazy="joined", foreign_keys=[created_by])


Index("projects_client_name_lower", Project.client_id, func.lower(Project.name), unique=True)
Index("projects_client_slug_lower", Project.client_id, func.lower(Project.slug), unique=True)


class AccessDenial(Base):
    """A project (or a whole client, when `project_id` is empty) that an account may not see or use.

    Everybody has access to everything by default; an administrator adds denials per account.
    Administrators ignore them. The rows go when the account, client or project is removed.
    """

    __tablename__ = "access_denials"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id", ondelete="CASCADE"), nullable=False)
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))


Index("access_denials_unique", AccessDenial.user_id, AccessDenial.client_id, func.coalesce(AccessDenial.project_id, 0),
      unique=True)


class QueueState(Base):
    """One row (id=1). Locking it serializes queue changes, like the legacy start.lock."""

    __tablename__ = "queue_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # The run shown as "current" (what current_job.json held); cleared on delete.
    current_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("training_jobs.id", ondelete="SET NULL", use_alter=True)
    )


class TrainingJob(Base):
    """A training run from queueing to its final status.

    Waiting and frozen jobs are ordered by `position`. Once launched, the row
    records the worker process and run files, as `current_job.json` did.
    """

    __tablename__ = "training_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    position: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[dict | None] = mapped_column(JSONB)
    requested_checkpoint_name: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_checkpoint_name: Mapped[str | None] = mapped_column(Text)
    config: Mapped[dict] = mapped_column(JSONB, nullable=False)
    pid: Mapped[int | None] = mapped_column(Integer)
    experiment_dir: Mapped[str | None] = mapped_column(Text)
    log_path: Mapped[str | None] = mapped_column(Text)
    progress_path: Mapped[str | None] = mapped_column(Text)
    checkpoint_copy: Mapped[str | None] = mapped_column(Text)
    checkpoint_name: Mapped[str | None] = mapped_column(Text)
    checkpoint_saved: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    # Set by the runner service (workers.mode "runner"): who runs it, when it last reported, how the process ended.
    runner_id: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_code: Mapped[int | None] = mapped_column(Integer)

    project: Mapped[Project] = relationship(lazy="joined")


class EvaluationJob(Base):
    """An evaluation of a checkpoint on a dataset, as `evaluation_job.json` did."""

    __tablename__ = "evaluation_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    pid: Mapped[int | None] = mapped_column(Integer)
    checkpoint: Mapped[str] = mapped_column(Text, nullable=False)
    checkpoint_name: Mapped[str] = mapped_column(Text, nullable=False)
    # "evaluation" (metrics) or "visualization" (heatmap / box pictures); both run in the same worker slot.
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="evaluation", server_default="evaluation")
    dataset_path: Mapped[str] = mapped_column(Text, nullable=False)
    output_dir: Mapped[str] = mapped_column(Text, nullable=False)
    log_path: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    metrics: Mapped[dict | None] = mapped_column(JSONB)
    # Set by the runner service (workers.mode "runner"): who runs it, when it last reported, how the process ended.
    runner_id: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exit_code: Mapped[int | None] = mapped_column(Integer)

    project: Mapped[Project] = relationship(lazy="joined")


class CheckpointArchive(Base):
    """A checkpoint (a .pth file of a project) that was put away: it stays on disk, untouched, and is only left
    out of the checkpoints list unless archived ones are asked for. No row means active."""

    __tablename__ = "checkpoint_archives"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    archived_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class SessionTag(Base):
    """Tags on a training session (experiment folder of a project), as its tags.json held."""

    __tablename__ = "session_tags"

    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="RESTRICT"), primary_key=True)
    experiment_name: Mapped[str] = mapped_column(Text, primary_key=True)
    tags: Mapped[list] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[dict | None] = mapped_column(JSONB)


class DatasetTrash(Base):
    """One entry of a dataset's deleted box (the hidden `.trash/<id>/` folder inside the dataset): an image with its
    mask, or a mask alone (`kind` "mask": the mask of an image that was moved to a good group). The files stay until
    someone wipes the entry; `state` says whether it is still in the box, was restored, or was wiped for good."""

    __tablename__ = "dataset_trash"
    __table_args__ = (
        CheckConstraint("state IN ('in_box', 'restored', 'wiped')", name="ck_dataset_trash_state"),
        CheckConstraint("kind IN ('image', 'mask')", name="ck_dataset_trash_kind"),
        Index("dataset_trash_box", "project_id", "dataset", "state"),
    )

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str | None] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(8), nullable=False, default="image")
    image_name: Mapped[str] = mapped_column(String(255), nullable=False)
    from_group: Mapped[str] = mapped_column(String(32), nullable=False)
    mask_name: Mapped[str | None] = mapped_column(String(255))
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    state: Mapped[str] = mapped_column(String(8), nullable=False, default="in_box")
    trashed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    trashed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DatasetImageEvent(Base):
    """History of the images of a dataset: a move between groups, a deletion into the deleted box, a restore, a wipe.
    The dataset is named as it was at the time (a rename of the dataset rewrites it)."""

    __tablename__ = "dataset_image_events"
    __table_args__ = (
        CheckConstraint("action IN ('moved', 'deleted', 'restored', 'purged')", name="ck_dataset_image_events_action"),
        Index("dataset_image_events_dataset", "project_id", "dataset", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    dataset: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str | None] = mapped_column(String(255))
    image_name: Mapped[str] = mapped_column(String(255), nullable=False)
    action: Mapped[str] = mapped_column(String(12), nullable=False)
    from_group: Mapped[str | None] = mapped_column(String(32))
    to_group: Mapped[str | None] = mapped_column(String(32))
    mask_note: Mapped[str | None] = mapped_column(String(160))
    trash_id: Mapped[str | None] = mapped_column(String(16))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
