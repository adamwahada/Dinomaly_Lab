"""Account administration (administrators only) and the people list for every member."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.app.api.dependencies import account_service, acting_admin, current_user, json_object, require_admin
from backend.app.schemas.auth import NewUser, SettingsPatch, UserPatch

router = APIRouter(prefix="/api", tags=["users"])


@router.get("/people")
def people(request: Request, _user: dict = Depends(current_user)) -> dict:
    """Names for "created by" labels, deleted accounts included."""
    return {"people": account_service(request).people()}


@router.get("/admin/users")
def list_users(request: Request, _admin: dict = Depends(require_admin)) -> dict:
    return {"users": account_service(request).list_users()}


@router.post("/admin/users")
async def create_user(request: Request, admin: dict = Depends(acting_admin)) -> JSONResponse:
    new = NewUser.from_payload(await json_object(request))
    user = account_service(request).create_user(
        new.email, new.password, name=new.name, is_admin=new.isAdmin, must_change_password=True,
        created_by=admin["id"],
    )
    return JSONResponse({"user": user}, status_code=201)


@router.patch("/admin/users/{user_id}")
async def update_user(user_id: int, request: Request, admin: dict = Depends(acting_admin)) -> dict:
    patch = UserPatch.from_payload(await json_object(request))
    return {"user": account_service(request).update_user(
        user_id, email=patch.email, name=patch.name, is_active=patch.isActive, is_admin=patch.isAdmin,
        actor_id=admin["id"],
    )}


@router.post("/admin/users/{user_id}/password")
async def reset_password(user_id: int, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """A temporary password; the person must replace it at their next sign-in."""
    payload = await json_object(request)
    return {"user": account_service(request).reset_password(user_id, str(payload.get("password") or ""))}


@router.delete("/admin/users/{user_id}")
def delete_user(user_id: int, request: Request, admin: dict = Depends(acting_admin)) -> dict:
    account_service(request).delete_user(user_id, actor_id=admin["id"])
    return {"ok": True}


@router.get("/admin/settings")
def get_settings(request: Request, _admin: dict = Depends(require_admin)) -> dict:
    return {"userCreationEnabled": account_service(request).creation_enabled()}


@router.patch("/admin/settings")
async def patch_settings(request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    patch = SettingsPatch.from_payload(await json_object(request))
    service = account_service(request)
    if patch.userCreationEnabled is not None:
        service.set_creation_enabled(patch.userCreationEnabled)
    return {"userCreationEnabled": service.creation_enabled()}


# -- which projects an account may use (default: all) -----------------------------------------------------


@router.get("/admin/access")
def access_summary(request: Request, _admin: dict = Depends(require_admin)) -> dict:
    """Per account: how many whole clients and single projects are taken away (accounts with none are absent)."""
    return {"access": {str(user): counts for user, counts in request.app.state.access_service.summary().items()}}


@router.get("/admin/users/{user_id}/access")
def get_access(user_id: int, request: Request, _admin: dict = Depends(require_admin)) -> dict:
    return request.app.state.access_service.matrix(user_id)


@router.put("/admin/users/{user_id}/access")
async def set_access(user_id: int, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Replace what this account is denied: {"deniedClients": [ids], "deniedProjects": [ids]}."""
    payload = await json_object(request)
    clients, projects = payload.get("deniedClients", []), payload.get("deniedProjects", [])
    if not isinstance(clients, list) or not isinstance(projects, list):
        raise ValueError("Send the denied clients and projects as lists of ids.")
    try:
        return request.app.state.access_service.set_denials(user_id, [int(c) for c in clients], [int(p) for p in projects])
    except (TypeError, ValueError):
        raise ValueError("Client and project ids must be numbers.") from None
