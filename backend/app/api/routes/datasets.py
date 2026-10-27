"""A project's datasets: browsing, image previews, ready datasets, and splitting."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import acting_user, current_user, json_object, require_admin
from backend.app.api.project_scope import dataset_service, scope
from backend.app.services.project_service import ProjectError

router = APIRouter(prefix="/api", tags=["datasets"])


@router.get("/browse")
def browse(request: Request, project_id: str = "", path: str = "", review: str = "",
           _user: dict = Depends(current_user)) -> dict:
    project = scope(request, project_id)
    service = dataset_service(request, project)
    try:
        listing = service.browse_anomaly_review(path) if review == "anomalies" else service.browse(path)
    except FileNotFoundError:  # gone (e.g. deleted by someone else while it was open): say so precisely
        raise ProjectError(404, "FOLDER_NOT_FOUND", "That folder does not exist any more.") from None
    listing["project"] = project.summary()
    return listing


@router.get("/ready")
def ready(request: Request, project_id: str = "", _user: dict = Depends(current_user)) -> dict:
    project = scope(request, project_id)
    return {"project": project.summary(), "datasets": dataset_service(request, project).list_ready()}


@router.get("/dataset-image")
def dataset_image(request: Request, project_id: str = "", path: str = "", mask: str = "",
                  _user: dict = Depends(current_user)) -> Response:
    return Response(
        dataset_service(request, scope(request, project_id)).preview(path, mask),
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.post("/split")
async def split(request: Request, _user: dict = Depends(acting_user)) -> dict:
    """Make a train/test dataset in the project from one of its folders (a new asset). With `replace_original`
    (administrators only) the result takes the place of the original dataset, which is deleted."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    service = dataset_service(request, project)
    if payload.get("replace_original"):
        require_admin(request)  # it deletes the original
        return await run_in_threadpool(request.app.state.asset_service.split_replacing, project, service, payload)
    return await run_in_threadpool(service.split, payload)


@router.post("/datasets/clone")
async def clone_dataset(request: Request, _user: dict = Depends(acting_user)) -> dict:
    """An independent copy of one of the project's datasets, to experiment on (for example with a colour conversion)."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    created = await run_in_threadpool(request.app.state.clone_service.clone, project, payload.get("source"), payload.get("name"))
    return {"ok": True, **created}


@router.post("/datasets/convert")
async def convert_dataset(request: Request, _user: dict = Depends(acting_user)) -> dict:
    """Give a clone's images a colour conversion (hsv, hs, lab_a or hue), in place. Originals cannot be converted."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    done = await run_in_threadpool(request.app.state.clone_service.convert, project, payload.get("name"), payload.get("mode"))
    return {"ok": True, **done}


@router.post("/datasets/merge")
async def merge_datasets(request: Request, _user: dict = Depends(acting_user)) -> dict:
    """Merge datasets with the same structure into a new dataset; the others are left out and reported with the
    reason. With `dry_run` nothing is made: the answer says what would be merged and what would not."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    return {"ok": True, **await run_in_threadpool(
        request.app.state.merge_service.merge, project, payload.get("sources"), payload.get("name"), bool(payload.get("dry_run")))}
