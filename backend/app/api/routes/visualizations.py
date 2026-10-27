"""Visualisations of a checkpoint: start one (heatmap or red boxes), list the saved ones, read one, serve its pictures."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from backend.app.api.access import access, mask_gpu_report
from backend.app.api.dependencies import acting_admin, acting_user, current_user, json_object
from backend.app.api.errors import ApiError
from backend.app.api.project_scope import scope
from backend.app.db.engine import transaction
from backend.app.repositories.job_repository import JobRepository
from backend.app.services.evaluation_service import EvaluationConflict

router = APIRouter(prefix="/api", tags=["visualizations"])


def service(request: Request):
    return request.app.state.visualization_service


@router.post("/visualize")
async def visualize(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    try:
        return {"job": await run_in_threadpool(request.app.state.evaluation_service.start_visualization, payload, project)}
    except EvaluationConflict as error:
        raise ApiError(409, str(error), extra={"gpu": mask_gpu_report(
            request.app.state.gpu_service.report(fresh=True), access(request))}) from None


@router.get("/visualizations")
def runs(request: Request, project_id: str = "", checkpoint: str = "", _user: dict = Depends(current_user)) -> dict:
    return {"visualizations": service(request).runs(scope(request, project_id), checkpoint)}


@router.get("/visualization")
def run(request: Request, project_id: str = "", checkpoint: str = "", name: str = "",
        _user: dict = Depends(current_user)) -> dict:
    return service(request).result(scope(request, project_id), checkpoint, name)


@router.get("/visualization-image")
def image(request: Request, project_id: str = "", checkpoint: str = "", name: str = "", panel: str = "",
          _user: dict = Depends(current_user)) -> FileResponse:
    path = service(request).panel(scope(request, project_id), checkpoint, name, panel)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/projects/{project_id}/checkpoints/{checkpoint}/visualizations/{name}")
def delete(project_id: int, checkpoint: str, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Remove a saved visualisation (administrators)."""
    project = scope(request, project_id)
    with transaction(request.app.state.sessions) as session:
        repository = JobRepository(session)
        repository.lock_queue()
        busy = [job.output_dir for job in repository.active_evaluations()]
        return {"ok": True, **service(request).delete(project, checkpoint, name, busy)}
