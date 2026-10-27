"""A project's training sessions and their tags."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from backend.app.api.dependencies import acting_user, current_user, json_object
from backend.app.api.project_scope import scope, session_service

router = APIRouter(prefix="/api", tags=["sessions"])


@router.get("/sessions")
def sessions(request: Request, project_id: str = "", _user: dict = Depends(current_user)) -> dict:
    project = scope(request, project_id)
    return {"project": project.summary(), "checkpoint_root": str(project.storage.checkpoints),
            "sessions": session_service(request, project).list()}


@router.get("/session")
def session(request: Request, project_id: str = "", name: str = "", _user: dict = Depends(current_user)) -> dict:
    return session_service(request, scope(request, project_id)).detail(name)


@router.get("/session/tags")
def tags(request: Request, project_id: str = "", name: str = "", _user: dict = Depends(current_user)) -> dict:
    return session_service(request, scope(request, project_id)).tags(name)


@router.post("/session/tags")
async def set_tags(request: Request, user: dict = Depends(acting_user)) -> dict:
    """Tags describe existing history, so they can still be edited in an archived project."""
    payload = await json_object(request)
    service = session_service(request, scope(request, payload.get("project_id")))
    service.session_dir(str(payload.get("name") or ""))
    return service.set_tags(str(payload.get("name") or ""), payload.get("tags"), user)
