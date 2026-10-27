"""PostgreSQL persistence for accounts, login sessions, failed sign-ins and settings."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.app.db.models import AppSetting, LoginFailure, LoginSession, User


class AuthRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # -- users ---------------------------------------------------------------

    def get_user(self, user_id: int) -> User | None:
        return self.session.get(User, user_id)

    def live_user(self, user_id: int) -> User | None:
        """The account unless it was deleted."""
        user = self.session.get(User, user_id)
        return user if user is not None and user.deleted_at is None else None

    def user_by_email(self, email: str) -> User | None:
        return self.session.scalars(
            select(User).where(User.email == email, User.deleted_at.is_(None))
        ).one_or_none()

    def email_taken(self, email: str, *, other_than: int | None = None) -> bool:
        query = select(User.id).where(User.email == email)
        if other_than is not None:
            query = query.where(User.id != other_than)
        return self.session.scalar(query) is not None

    def name_taken(self, name: str, *, other_than: int | None = None) -> bool:
        query = select(User.id).where(func.lower(User.name) == name.lower(), User.deleted_at.is_(None))
        if other_than is not None:
            query = query.where(User.id != other_than)
        return self.session.scalar(query) is not None

    def add_user(self, user: User) -> User:
        self.session.add(user)
        self.session.flush()
        return user

    def live_users(self) -> list[User]:
        return list(self.session.scalars(
            select(User).where(User.deleted_at.is_(None)).order_by(User.created_at, User.id)
        ))

    def all_users(self) -> list[User]:
        return list(self.session.scalars(select(User).order_by(func.lower(User.name))))

    def active_admin_count(self) -> int:
        return self.session.scalar(
            select(func.count()).select_from(User).where(
                User.is_admin.is_(True), User.is_active.is_(True), User.deleted_at.is_(None)
            )
        ) or 0

    # -- login sessions ------------------------------------------------------

    def add_session(self, login: LoginSession) -> LoginSession:
        self.session.add(login)
        self.session.flush()
        return login

    def session_by_token_hash(self, token_hash: str) -> LoginSession | None:
        return self.session.scalars(
            select(LoginSession).where(LoginSession.token_hash == token_hash)
        ).one_or_none()

    def user_sessions(self, user_id: int) -> list[LoginSession]:
        return list(self.session.scalars(
            select(LoginSession).where(LoginSession.user_id == user_id).order_by(LoginSession.last_seen_at.desc())
        ))

    def get_session(self, session_id: int) -> LoginSession | None:
        return self.session.get(LoginSession, session_id)

    def delete_session(self, login: LoginSession) -> None:
        self.session.delete(login)

    def delete_user_sessions(self, user_id: int, *, keep_id: int | None = None) -> None:
        query = delete(LoginSession).where(LoginSession.user_id == user_id)
        if keep_id is not None:
            query = query.where(LoginSession.id != keep_id)
        self.session.execute(query)

    def delete_expired_sessions(self, now: datetime, idle_before: datetime) -> None:
        self.session.execute(delete(LoginSession).where(
            (LoginSession.expires_at <= now) | (LoginSession.last_seen_at < idle_before)
        ))

    # -- failed sign-ins -----------------------------------------------------

    def failures_since(self, key: str, since: datetime) -> list[datetime]:
        return list(self.session.scalars(
            select(LoginFailure.at).where(LoginFailure.key == key, LoginFailure.at > since).order_by(LoginFailure.at)
        ))

    def add_failure(self, key: str, at: datetime) -> None:
        self.session.add(LoginFailure(key=key, at=at))

    def clear_failures(self, *, key: str | None = None, before: datetime | None = None) -> None:
        query = delete(LoginFailure)
        if key is not None:
            query = query.where(LoginFailure.key == key)
        if before is not None:
            query = query.where(LoginFailure.at < before)
        self.session.execute(query)

    # -- settings ------------------------------------------------------------

    def setting(self, key: str, default: object = None) -> object:
        row = self.session.get(AppSetting, key)
        return default if row is None else row.value

    def set_setting(self, key: str, value: object) -> None:
        row = self.session.get(AppSetting, key)
        if row is None:
            self.session.add(AppSetting(key=key, value=value))
        else:
            row.value = value
