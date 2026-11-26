"""Editing the images of a dataset: move between groups, delete into the deleted box, restore, wipe, history.

Moving, deleting and restoring need an active project; wiping the deleted box for good is for administrators.
See services/dataset_image_service.py for the rules.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import acting_admin, acting_user, current_user, json_object
from backend.app.api.project_scope import scope

router = APIRouter(prefix="/api/projects/{project_id}/datasets/{dataset}", tags=["dataset images"])


def images(request: Request):
    return request.app.state.dataset_image_service


def _everything(payload: dict) -> tuple[object, bool]:
    return payload.get("ids"), bool(payload.get("all"))


@router.post("/images/move")
async def move_images(project_id: int, dataset: str, request: Request, user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, project_id, new_assets=True)
    return {"ok": True, **await run_in_threadpool(
        images(request).move, project, dataset, payload.get("items"), payload.get("to"), user["id"])}


@router.post("/images/delete")
async def delete_images(project_id: int, dataset: str, request: Request, user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, project_id, new_assets=True)
    return {"ok": True, **await run_in_threadpool(images(request).delete, project, dataset, payload.get("items"), user["id"])}


@router.get("/images/history")
def image_history(project_id: int, dataset: str, request: Request, limit: int = 100, offset: int = 0,
                  _user: dict = Depends(current_user)) -> dict:
    return images(request).history(scope(request, project_id), dataset, limit, offset)


@router.get("/trash")
def deleted_box(project_id: int, dataset: str, request: Request, _user: dict = Depends(current_user)) -> dict:
    return images(request).trash(scope(request, project_id), dataset)


@router.get("/trash/{entry_id}/image")
def deleted_image(project_id: int, dataset: str, entry_id: str, request: Request,
                  _user: dict = Depends(current_user)) -> Response:
    data = images(request).trash_preview(scope(request, project_id), dataset, entry_id)
    return Response(data, media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/trash/restore")
async def restore_images(project_id: int, dataset: str, request: Request, user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, project_id, new_assets=True)
    ids, everything = _everything(payload)
    return {"ok": True, **await run_in_threadpool(images(request).restore, project, dataset, ids, everything, user["id"])}


@router.post("/trash/purge")
async def wipe_images(project_id: int, dataset: str, request: Request, admin: dict = Depends(acting_admin)) -> dict:
    """Remove entries of the deleted box from the server for good."""
    payload = await json_object(request)
    project = scope(request, project_id)
    ids, everything = _everything(payload)
    return {"ok": True, **await run_in_threadpool(images(request).purge, project, dataset, ids, everything, admin["id"])}
