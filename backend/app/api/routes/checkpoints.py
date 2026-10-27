"""A project's checkpoints and their details."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from backend.app.api.access import access
from backend.app.api.dependencies import acting_user, current_user, json_object
from backend.app.api.project_scope import checkpoint_service, scope
from backend.app.services.checkpoint_service import checkpoint_file
from backend.app.services.project_service import ProjectError
from backend.app.services.queue_service import job_active

router = APIRouter(prefix="/api", tags=["checkpoints"])


@router.get("/checkpoints")
def checkpoints(request: Request, project_id: str = "", _user: dict = Depends(current_user)) -> dict:
    project = scope(request, project_id)
    archived = request.app.state.checkpoint_archive_service.archived(project.id)
    items = checkpoint_service(request, project).list()
    for item in items:  # archived ones are still listed, marked: the page decides what to show
        item["archived"] = item["name"] in archived
        item["archived_at"] = archived.get(item["name"])
    return {"project": project.summary(), "checkpoint_root": str(project.storage.checkpoints), "checkpoints": items}


def existing(project, name: object):
    """The checkpoint file of that name in the project, or a 404."""
    try:
        return checkpoint_file(str(name or ""), project.storage.checkpoints.resolve())
    except (ValueError, FileNotFoundError):
        raise ProjectError(404, "CHECKPOINT_NOT_FOUND", "That checkpoint does not exist.") from None


@router.get("/checkpoints/download")
def download(request: Request, project_id: str = "", name: str = "", _user: dict = Depends(current_user)) -> FileResponse:
    """The checkpoint's weights file, as an attachment (streamed: it can be hundreds of MB)."""
    path = existing(scope(request, project_id), name)
    return FileResponse(path, filename=path.name, media_type="application/octet-stream",
                        headers={"Cache-Control": "private, no-store"})


@router.post("/checkpoints/archive")
async def archive(request: Request, user: dict = Depends(acting_user)) -> dict:
    """Put a checkpoint away: it stays on disk and leaves the default list."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    path = existing(project, payload.get("name"))
    request.app.state.checkpoint_archive_service.archive(project.id, path.name, user["id"])
    return {"ok": True, "name": path.name, "archived": True}


@router.post("/checkpoints/unarchive")
async def unarchive(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    path = existing(project, payload.get("name"))
    request.app.state.checkpoint_archive_service.unarchive(project.id, path.name)
    return {"ok": True, "name": path.name, "archived": False}


@router.get("/checkpoint")
def checkpoint(request: Request, project_id: str = "", name: str = "", _user: dict = Depends(current_user)) -> dict:
    state = request.app.state
    project = scope(request, project_id)
    detail = checkpoint_service(request, project).detail(name)
    detail["project"] = project.summary()
    job = state.evaluation_service.current()
    detail["evaluation_job"] = job if job is None or access(request).allows_ref(job.get("project")) else None
    detail["training_active"] = job_active(state.queue_service.current_job())
    return detail
