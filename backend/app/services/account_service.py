"""Account rules shared by the HTTP API and the command line.

Nobody signs up: the administrator creates accounts with a temporary
password that the person must replace at their first sign-in. The last
active administrator cannot be banned, demoted or deleted; nobody deletes
their own account. Deleting is soft: the row stays, the e-mail is freed.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session, sessionmaker

from backend.app.db.engine import transaction
from backend.app.db.models import User
from backend.app.repositories.auth_repository import AuthRepository
from backend.app.services.passwords import hash_password, password_problem, verify_password

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+$")
NAME_MAX_LENGTH = 120
USER_CREATION_SETTING = "user_creation_enabled"


class AccountError(Exception):
    """A refused account operation: HTTP status, stable code, message for people."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def normalize_email(email: str) -> str:
    return str(email or "").strip().lower()


def check_email(email: str) -> str:
    """The e-mail only identifies the account (nothing is sent to it)."""
    value = normalize_email(email)
    if len(value) > 254 or not EMAIL_RE.match(value):
        raise AccountError(400, "INVALID_EMAIL",
                           "Enter an e-mail like name@company (it does not have to be a real address).")
    return value


def public_user(user: User) -> dict:
    """What the API shows about an account. Never a password or its hash."""
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "isAdmin": bool(user.is_admin),
        "isActive": bool(user.is_active),
        "mustChangePassword": bool(user.must_change_password),
        "createdAt": _iso(user.created_at),
        "lastLoginAt": _iso(user.last_login_at),
    }


def _check_password(password: str, user: User | None = None, email: str = "") -> None:
    problem = password_problem(str(password or ""), email=user.email if user else email,
                               old_hash=user.password_hash if user else None)
    if problem:
        raise AccountError(400, "WEAK_PASSWORD", problem)


class AccountService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    # -- reading -------------------------------------------------------------

    def list_users(self) -> list[dict]:
        with transaction(self.sessions) as session:
            return [{**public_user(user), "createdBy": user.created_by}
                    for user in AuthRepository(session).live_users()]

    def people(self) -> list[dict]:
        """Everybody who may appear as an author, deleted accounts included."""
        with transaction(self.sessions) as session:
            return [{"id": user.id, "name": user.name, "deleted": user.deleted_at is not None}
                    for user in AuthRepository(session).all_users()]

    def user_id_by_email(self, email: str) -> int:
        with transaction(self.sessions) as session:
            user = AuthRepository(session).user_by_email(normalize_email(email))
            if user is None:
                raise AccountError(404, "NOT_FOUND", f"No account with the e-mail {normalize_email(email)}.")
            return user.id

    def creation_enabled(self) -> bool:
        with transaction(self.sessions) as session:
            return bool(AuthRepository(session).setting(USER_CREATION_SETTING, True))

    # -- changing ------------------------------------------------------------

    def set_creation_enabled(self, enabled: bool) -> bool:
        with transaction(self.sessions) as session:
            AuthRepository(session).set_setting(USER_CREATION_SETTING, bool(enabled))
        return bool(enabled)

    def create_user(self, email: str, password: str, *, name: str = "", is_admin: bool = False,
                    must_change_password: bool = True, created_by: int | None = None,
                    check_switch: bool = True) -> dict:
        email = check_email(email)
        _check_password(password, email=email)
        display = str(name or "").strip()[:NAME_MAX_LENGTH]
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            if check_switch and not repository.setting(USER_CREATION_SETTING, True):
                raise AccountError(403, "USER_CREATION_DISABLED",
                                   "Creating accounts is switched off. Switch it on in the Users page.")
            if repository.email_taken(email):
                raise AccountError(409, "EMAIL_TAKEN", "An account with this e-mail already exists.")
            if display and repository.name_taken(display):
                raise AccountError(409, "NAME_TAKEN", f"The name {display!r} is already used by another account.")
            user = repository.add_user(User(
                email=email, name=display or self._free_name(repository, email.split("@")[0]),
                password_hash=hash_password(password), is_admin=bool(is_admin), is_active=True,
                must_change_password=bool(must_change_password), created_by=created_by, created_at=_now(),
            ))
            return {**public_user(user), "createdBy": user.created_by}

    @staticmethod
    def _free_name(repository: AuthRepository, wanted: str) -> str:
        base = (wanted.strip() or "user")[:NAME_MAX_LENGTH - 4]
        name, number = base, 1
        while repository.name_taken(name):
            number += 1
            name = f"{base}-{number}"
        return name

    def update_user(self, user_id: int, *, email: str | None = None, name: str | None = None,
                    is_active: bool | None = None, is_admin: bool | None = None,
                    actor_id: int | None = None) -> dict:
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            user = self._target(repository, user_id)
            removes_admin = (is_active is False and user.is_active) or (is_admin is False and user.is_admin)
            if removes_admin and user.is_admin and user.is_active and repository.active_admin_count() <= 1:
                raise AccountError(409, "LAST_ADMIN",
                                   "This is the only active administrator: make someone else administrator first.")
            if is_active is False and actor_id == user.id:
                raise AccountError(409, "SELF_BAN", "You cannot ban your own account.")
            if email is not None:
                value = check_email(email)
                if value != user.email:
                    if repository.email_taken(value, other_than=user.id):
                        raise AccountError(409, "EMAIL_TAKEN", "An account with this e-mail already exists.")
                    user.email = value
            if name is not None and name.strip() and name.strip() != user.name:
                display = name.strip()[:NAME_MAX_LENGTH]
                if repository.name_taken(display, other_than=user.id):
                    raise AccountError(409, "NAME_TAKEN", "This name is already used by another account.")
                user.name = display
            if is_admin is not None:
                user.is_admin = bool(is_admin)
            if is_active is not None:
                user.is_active = bool(is_active)
                if not user.is_active:
                    repository.delete_user_sessions(user.id)
            return {**public_user(user), "createdBy": user.created_by}

    def reset_password(self, user_id: int, password: str) -> dict:
        """The administrator sets a temporary password; every session of the person ends."""
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            user = self._target(repository, user_id)
            _check_password(password, user)
            user.password_hash = hash_password(password)
            user.must_change_password = True
            repository.delete_user_sessions(user.id)
            return {**public_user(user), "createdBy": user.created_by}

    def change_own_password(self, user_id: int, current: str, new: str, confirm: str,
                            keep_session_id: int | None) -> dict:
        """The person's own change: keeps the current session, ends the others."""
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            user = self._target(repository, user_id)
            if not verify_password(str(current or ""), user.password_hash):
                raise AccountError(400, "WRONG_PASSWORD", "The current password is not correct.")
            if new != confirm:
                raise AccountError(400, "PASSWORD_MISMATCH", "The two new passwords are not the same.")
            _check_password(new, user)
            user.password_hash = hash_password(new)
            user.must_change_password = False
            repository.delete_user_sessions(user.id, keep_id=keep_session_id)
            return public_user(user)

    def delete_user(self, user_id: int, *, actor_id: int | None = None) -> None:
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            user = self._target(repository, user_id)
            if actor_id == user.id:
                raise AccountError(409, "SELF_DELETE", "You cannot delete your own account.")
            if user.is_admin and user.is_active and repository.active_admin_count() <= 1:
                raise AccountError(409, "LAST_ADMIN", "This is the only active administrator.")
            user.deleted_at = _now()
            user.is_active = False
            user.is_admin = False
            user.email = f"deleted-{user.id}@deleted.invalid"
            user.password_hash = "!"
            repository.delete_user_sessions(user.id)

    @staticmethod
    def _target(repository: AuthRepository, user_id: int) -> User:
        user = repository.live_user(user_id)
        if user is None:
            raise AccountError(404, "NOT_FOUND", "Account not found.")
        return user
