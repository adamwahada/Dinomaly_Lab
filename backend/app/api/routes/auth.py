"""Sign-in, sign-out, current user, own password, and own sessions."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.app.api.dependencies import (
    SESSION_COOKIE, account_service, acting_session_user, acting_user, auth_service, current_user, is_secure,
    json_object, require_same_origin, session_token, session_user, signed_in,
)
from backend.app.api.errors import ApiError
from backend.app.schemas.auth import LoginRequest, PasswordChange

router = APIRouter(prefix="/api/auth", tags=["auth"])

CLEAR_COOKIE = f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"


def _session_cookie(token: str, persistent: bool, max_age: int) -> str:
    # "Keep me logged in" unticked: no Max-Age, so the cookie ends with the browser.
    lifetime = f" Max-Age={max_age};" if persistent else ""
    return f"{SESSION_COOKIE}={token}; Path=/;{lifetime} HttpOnly; Secure; SameSite=Strict"


@router.post("/login")
async def login(request: Request) -> JSONResponse:
    """The only /api route open without a session."""
    payload = await json_object(request)
    if not is_secure(request):
        raise ApiError(426, "Sign-in is available only over HTTPS.")
    require_same_origin(request, "Cross-origin sign-in is not allowed.")
    credentials = LoginRequest.from_payload(payload)
    service = auth_service(request)
    result = service.login(
        credentials.email, credentials.password, remember=credentials.remember,
        client=request.client.host if request.client else "", user_agent=request.headers.get("user-agent", ""),
    )
    return JSONResponse({"user": result.user},
                        headers={"Set-Cookie": _session_cookie(result.token, result.persistent,
                                                               service.max_age_seconds)})


@router.post("/logout")
def logout(request: Request, _user: dict = Depends(acting_session_user)) -> JSONResponse:
    auth_service(request).logout(session_token(request))
    return JSONResponse({"ok": True}, headers={"Set-Cookie": CLEAR_COOKIE})


@router.get("/me")
def me(user: dict = Depends(session_user)) -> dict:
    return {"user": user}


@router.post("/password")
async def change_password(request: Request, user: dict = Depends(acting_session_user)) -> dict:
    change = PasswordChange.from_payload(await json_object(request))
    updated = account_service(request).change_own_password(
        user["id"], change.current, change.new, change.confirm, keep_session_id=signed_in(request).session_id,
    )
    return {"user": updated}


@router.get("/sessions")
def my_sessions(request: Request, user: dict = Depends(current_user)) -> dict:
    return {"sessions": auth_service(request).list_sessions(user["id"], signed_in(request).session_id)}


@router.delete("/sessions/{session_id}")
def end_session(session_id: int, request: Request, user: dict = Depends(acting_user)) -> dict:
    auth_service(request).end_session(user["id"], session_id)
    return {"ok": True}
