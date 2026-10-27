"""Request checks shared by the API routes: body, origin, signed-in user, admin.

Every /api route declares one guard below as a dependency; the app refuses to
start when a route has none (see main.check_route_guards). Guards whose name
starts with `acting_` also require a same-origin request: use them on every
route that changes something.
"""

from __future__ import annotations

import json
from urllib.parse import urlparse

from fastapi import Request

from backend.app.api.errors import ApiError
from backend.app.services.account_service import AccountService
from backend.app.services.auth_service import AuthService, SignedIn

SESSION_COOKIE = "dinomaly_session"
MAX_BODY_BYTES = 64 * 1024


def auth_service(request: Request) -> AuthService:
    return request.app.state.auth_service


def account_service(request: Request) -> AccountService:
    return request.app.state.account_service


def is_secure(request: Request) -> bool:
    """HTTPS to this app, or to a trusted proxy that forwarded the scheme."""
    return request.url.scheme == "https"


def same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return False
    parsed = urlparse(origin)
    expected = "https" if is_secure(request) else "http"
    return parsed.scheme == expected and parsed.netloc == request.headers.get("host", "")


def require_same_origin(request: Request, message: str = "Cross-origin requests are not allowed.") -> None:
    if not same_origin(request):
        raise ApiError(403, message)


def session_token(request: Request) -> str:
    return request.cookies.get(SESSION_COOKIE) or ""


def signed_in(request: Request) -> SignedIn:
    """The session behind the cookie (looked up once per request), or 401."""
    cached = getattr(request.state, "signed_in", None)
    if cached is not None:
        return cached
    found = auth_service(request).authenticate(session_token(request))
    if found is None:
        raise ApiError(401, "Sign in with your Dinomaly account to continue.", extra={"code": "NOT_SIGNED_IN"})
    request.state.signed_in = found
    return found


def session_user(request: Request) -> dict:
    """Any signed-in account, even one that must still replace a temporary password.
    Only for /api/auth/me, /api/auth/password and /api/auth/logout."""
    return signed_in(request).user


def current_user(request: Request) -> dict:
    """The signed-in account, refused while it still has a temporary password."""
    user = session_user(request)
    if user["mustChangePassword"]:
        raise ApiError(403, "Choose a new password before using Dinomaly.",
                       extra={"code": "PASSWORD_CHANGE_REQUIRED"})
    return user


def require_admin(request: Request) -> dict:
    user = current_user(request)
    if not user["isAdmin"]:
        raise ApiError(403, "Only an administrator can do this.", extra={"code": "ADMIN_ONLY"})
    return user


def acting_session_user(request: Request) -> dict:
    require_same_origin(request)
    return session_user(request)


def acting_user(request: Request) -> dict:
    require_same_origin(request)
    return current_user(request)


def acting_admin(request: Request) -> dict:
    require_same_origin(request)
    return require_admin(request)


READ_GUARDS = frozenset({session_user, current_user, require_admin})
ACTING_GUARDS = frozenset({acting_session_user, acting_user, acting_admin})


async def json_object(request: Request) -> dict:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise ApiError(400, "Request body is too large.")
    try:
        payload = json.loads(body or b"{}")
    except ValueError as error:
        raise ApiError(400, str(error)) from None
    if not isinstance(payload, dict):
        raise ApiError(400, "Expected a JSON object.")
    return payload
