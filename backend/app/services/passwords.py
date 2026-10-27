"""scrypt password hashing and the password rules.

A hash is stored as one string, "scrypt$N$r$p$salt$key" (urlsafe base64),
so its parameters travel with it. Hashes from before e-mail logins were
converted to this form by migration 0005 and verify unchanged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

SCRYPT_N = 1 << 15
SCRYPT_R = 8
SCRYPT_P = 1
# Refuse stored parameters above this (a corrupt row must not exhaust memory).
SCRYPT_MAX_N = 1 << 17

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # OpenSSL's default limit (32 MiB) is exactly what N=2**15, r=8 needs, and is refused.
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32,
                          maxmem=2 * 128 * n * r + 1024 * 1024)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_encode(salt)}${_encode(key)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, key = stored.split("$")
        n, r, p = int(n), int(r), int(p)
        if scheme != "scrypt" or not 1 < n <= SCRYPT_MAX_N or not 0 < r <= 16 or not 0 < p <= 4:
            return False
        actual = _scrypt(password, _decode(salt), n, r, p)
        return hmac.compare_digest(actual, _decode(key))
    except (ValueError, UnicodeError):
        return False


def password_problem(password: str, *, email: str = "", old_hash: str | None = None) -> str | None:
    """Why a new password is not acceptable, or None when it is fine."""
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        return f"Choose a password of {PASSWORD_MIN_LENGTH} to {PASSWORD_MAX_LENGTH} characters."
    if not password.strip():
        return "The password must not be only spaces."
    lowered = password.lower()
    if email and lowered in (email.lower(), email.split("@")[0].lower()):
        return "The password must not be the same as the e-mail."
    if old_hash and verify_password(password, old_hash):
        return "Choose a password different from the current one."
    return None


# Verified against when the e-mail is unknown, so the answer takes as long either way.
DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
