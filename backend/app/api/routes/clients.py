"""Clients and their projects.

Any member creates, edits, archives and reactivates the ones they have access to; only an
administrator deletes (an empty client, or a project: one with data needs its exact name).
Clients and projects an account is kept away from are left out of lists and refused by id.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from backend.app.api.access import access
from backend.app.api.dependencies import acting_admin, acting_user, current_user, json_object
from backend.app.api.project_scope import project_service
from backend.app.schemas.projects import STATUSES, client_id_of

router = APIRouter(prefix="/api", tags=["clients"])


def _status_filter(status: str) -> str | None:
    status = status.strip().lower()
    if status in ("", "all"):
        return None
    if status not in STATUSES:
        raise ValueError("status must be active, archived or all.")
    return status


def _optional_id(value: str, label: str) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{label} must be a number.") from None


# -- clients ----------------------------------------------------------------------------------


@router.get("/clients")
def list_clients(request: Request, q: str = "", status: str = "", _user: dict = Depends(current_user)) -> dict:
    return {"clients": project_service(request).list_clients(q, _status_filter(status), access(request))}


@router.post("/clients")
async def create_client(request: Request, user: dict = Depends(acting_user)) -> JSONResponse:
    client = project_service(request).create_client(await json_object(request), user["id"])
    return JSONResponse({"client": client}, status_code=201)


@router.get("/clients/{client_id}")
def get_client(client_id: int, request: Request, _user: dict = Depends(current_user)) -> dict:
    return {"client": project_service(request).get_client(client_id, access(request))}


@router.patch("/clients/{client_id}")
async def update_client(client_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_client(client_id, access(request))
    return {"client": project_service(request).update_client(client_id, await json_object(request))}


@router.post("/clients/{client_id}/archive")
def archive_client(client_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_client(client_id, access(request))
    return {"client": project_service(request).update_client(client_id, {"status": "archived"})}


@router.post("/clients/{client_id}/reactivate")
def reactivate_client(client_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_client(client_id, access(request))
    return {"client": project_service(request).update_client(client_id, {"status": "active"})}


@router.delete("/clients/{client_id}")
def delete_client(client_id: int, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Only a client without projects: delete or archive its projects first."""
    project_service(request).delete_client(client_id)
    return {"ok": True}


# -- projects ---------------------------------------------------------------------------------


@router.get("/projects")
def list_projects(request: Request, client_id: str = "", q: str = "", status: str = "", accepting: str = "",
                  _user: dict = Depends(current_user)) -> dict:
    """`accepting=1`: only projects that can take new assets (active, of an active client)."""
    return {"projects": project_service(request).list_projects(
        _optional_id(client_id, "client_id"), q, _status_filter(status), accepting=accepting == "1",
        access=access(request),
    )}


@router.post("/projects")
async def create_project(request: Request, user: dict = Depends(acting_user)) -> JSONResponse:
    payload = await json_object(request)
    project_service(request).check_client(client_id_of(payload), access(request))
    project = project_service(request).create_project(client_id_of(payload), payload, user["id"])
    return JSONResponse({"project": project}, status_code=201)


@router.post("/clients/{client_id}/projects")
async def create_client_project(client_id: int, request: Request, user: dict = Depends(acting_user)) -> JSONResponse:
    project_service(request).check_client(client_id, access(request))
    project = project_service(request).create_project(client_id, await json_object(request), user["id"])
    return JSONResponse({"project": project}, status_code=201)


@router.get("/projects/{project_id}")
def get_project(project_id: int, request: Request, _user: dict = Depends(current_user)) -> dict:
    return {"project": project_service(request).get_project(project_id, access(request))}


@router.patch("/projects/{project_id}")
async def update_project(project_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_project(project_id, access(request))
    return {"project": project_service(request).update_project(project_id, await json_object(request))}


@router.post("/projects/{project_id}/archive")
def archive_project(project_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_project(project_id, access(request))
    return {"project": project_service(request).update_project(project_id, {"status": "archived"})}


@router.post("/projects/{project_id}/reactivate")
def reactivate_project(project_id: int, request: Request, _user: dict = Depends(acting_user)) -> dict:
    project_service(request).check_project(project_id, access(request))
    return {"project": project_service(request).update_project(project_id, {"status": "active"})}


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, request: Request, confirm: str = "", _admin: dict = Depends(acting_admin)) -> dict:
    """An empty project goes at once; one with data needs `confirm` to be its exact name, and takes all of it along."""
    return {"ok": True, **request.app.state.asset_service.delete_project(project_id, confirm)}


# -- run history --------------------------------------------------------------------------------


@router.get("/runs")
def runs(request: Request, project_id: str = "", client_id: str = "", _user: dict = Depends(current_user)) -> dict:
    """Training runs and evaluations recorded by the platform, newest first, filtered by project or client."""
    view = access(request)
    wanted_project, wanted_client = _optional_id(project_id, "project_id"), _optional_id(client_id, "client_id")
    if wanted_project is not None:
        project_service(request).check_project(wanted_project, view)
    if wanted_client is not None:
        project_service(request).check_client(wanted_client, view)
    history = request.app.state.queue_service.history(project_id=wanted_project, client_id=wanted_client)
    if not view.unrestricted:
        history = {"runs": [job for job in history["runs"] if view.allows_ref(job.get("project"))],
                   "evaluations": [job for job in history["evaluations"] if view.allows_ref(job.get("project"))]}
    return history
