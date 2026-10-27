"""Sign-in policy: password checks, server-side sessions, and throttling.

A sign-in is a row in `login_sessions`. The browser keeps a random token in
an HttpOnly cookie; the database stores only an HMAC of it keyed with the
configured secret. A session ends `session_max_age_days` after sign-in at
the latest, after `session_idle_days` unused, at sign-out, when the account
is banned or deleted, and when its password is changed or reset.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session, sessionmaker

from backend.app.config_loader import AuthConfig
from backend.app.db.engine import transaction
from backend.app.db.models import LoginSession
from backend.app.repositories.auth_repository import AuthRepository
from backend.app.services.account_service import AccountError, normalize_email, public_user
from backend.app.services.passwords import DUMMY_HASH, PASSWORD_MAX_LENGTH, verify_password

# last_seen_at is written at most this often per session.
TOUCH_EVERY = timedelta(seconds=60)
TOKEN_MAX_LENGTH = 256
BAD_CREDENTIALS = "The e-mail and password you entered don't match."


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class SignedIn:
    user: dict
    session_id: int


@dataclass(frozen=True)
class NewLogin:
    token: str
    user: dict
    persistent: bool


class AuthService:
    def __init__(self, sessions: sessionmaker[Session], config: AuthConfig) -> None:
        self.sessions = sessions
        self.secret = config.secret_key().encode("utf-8")
        self.max_age = timedelta(days=config.session_max_age_days)
        self.idle = timedelta(days=config.session_idle_days)
        self.max_failures = config.login_max_failures
        self.window = timedelta(seconds=config.login_window_seconds)

    @property
    def max_age_seconds(self) -> int:
        return int(self.max_age.total_seconds())

    def _token_hash(self, token: str) -> str:
        return hmac.new(self.secret, token.encode("utf-8"), hashlib.sha256).hexdigest()

    def login(self, email: str, password: str, *, remember: bool, client: str,
              user_agent: str = "") -> NewLogin:
        email = normalize_email(email)
        password = str(password or "")
        key = f"{client}|{email}"[:400]
        now = _now()
        # A refusal is raised only after the transaction commits, so failures are kept.
        refusal: AccountError | None = None
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            recent = repository.failures_since(key, now - self.window)
            if len(recent) >= self.max_failures:
                retry = max(1, int((recent[0] + self.window - now).total_seconds()))
                raise AccountError(429, "TOO_MANY_ATTEMPTS",
                                   f"Too many failed attempts. Try again in {-(-retry // 60)} minute(s).")
            user = repository.user_by_email(email) if email else None
            # Unknown e-mail: verify against a dummy hash so the answer takes as long.
            valid = verify_password(password[:PASSWORD_MAX_LENGTH + 1],
                                    user.password_hash if user else DUMMY_HASH)
            if not (user and valid and len(password) <= PASSWORD_MAX_LENGTH):
                repository.clear_failures(before=now - self.window)
                repository.add_failure(key, now)
                refusal = AccountError(401, "BAD_CREDENTIALS", BAD_CREDENTIALS)
            elif not user.is_active:
                refusal = AccountError(403, "ACCOUNT_DISABLED",
                                       "This account has been disabled. Contact the administrator.")
        if refusal is not None:
            raise refusal
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            user = repository.live_user(user.id)
            if user is None or not user.is_active:  # deleted or banned a moment ago
                raise AccountError(401, "BAD_CREDENTIALS", BAD_CREDENTIALS)
            repository.clear_failures(key=key)
            repository.delete_expired_sessions(now, now - self.idle)
            token = secrets.token_urlsafe(32)
            repository.add_session(LoginSession(
                user_id=user.id, token_hash=self._token_hash(token), created_at=now, last_seen_at=now,
                expires_at=now + self.max_age, persistent=bool(remember),
                user_agent=(user_agent or "")[:300] or None, ip=client[:64] or None,
            ))
            user.last_login_at = now
            return NewLogin(token=token, user=public_user(user), persistent=bool(remember))

    def authenticate(self, token: str, *, touch: bool = True) -> SignedIn | None:
        """The signed-in account for a cookie token, or None (expired sessions are removed). `touch=False` checks
        without counting as activity (the live-update stream must not keep an unattended session alive)."""
        if not token or len(token) > TOKEN_MAX_LENGTH:
            return None
        now = _now()
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            login = repository.session_by_token_hash(self._token_hash(token))
            if login is None:
                return None
            user = repository.live_user(login.user_id)
            if now >= login.expires_at or now - login.last_seen_at > self.idle or user is None or not user.is_active:
                repository.delete_session(login)
                return None
            if touch and now - login.last_seen_at >= TOUCH_EVERY:
                login.last_seen_at = now
            return SignedIn(user=public_user(user), session_id=login.id)

    def public_user_by_id(self, user_id: int) -> dict | None:
        """An account's public record, or None when it was deleted."""
        with transaction(self.sessions) as session:
            user = AuthRepository(session).live_user(user_id)
            return public_user(user) if user is not None else None

    def logout(self, token: str) -> None:
        if not token or len(token) > TOKEN_MAX_LENGTH:
            return
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            login = repository.session_by_token_hash(self._token_hash(token))
            if login is not None:
                repository.delete_session(login)

    def list_sessions(self, user_id: int, current_id: int) -> list[dict]:
        with transaction(self.sessions) as session:
            return [{
                "id": login.id,
                "createdAt": login.created_at.isoformat(),
                "lastSeenAt": login.last_seen_at.isoformat(),
                "expiresAt": login.expires_at.isoformat(),
                "persistent": login.persistent,
                "userAgent": login.user_agent,
                "ip": login.ip,
                "current": login.id == current_id,
            } for login in AuthRepository(session).user_sessions(user_id)]

    def end_session(self, user_id: int, session_id: int) -> None:
        with transaction(self.sessions) as session:
            repository = AuthRepository(session)
            login = repository.get_session(session_id)
            if login is None or login.user_id != user_id:
                raise AccountError(404, "NOT_FOUND", "Session not found.")
            repository.delete_session(login)
