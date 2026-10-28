"""Evaluation status, start, and stop."""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, Request

from backend.app.api.dependencies import acting_admin, acting_user, current_user, json_object
from backend.app.api.access import access, mask_gpu_report, require_job_access
from backend.app.api.errors import ApiError
from backend.app.api.project_scope import scope
from backend.app.services.evaluation_service import EvaluationConflict

router = APIRouter(prefix="/api", tags=["evaluations"])


@router.get("/evaluation")
def status(request: Request, _user: dict = Depends(current_user)) -> dict:
    evaluations = request.app.state.evaluation_service
    job = evaluations.current()
    if job is not None and not access(request).allows_ref(job.get("project")):
        job = None  # another project's evaluation is not shown
    return {"job": job, "training_active": evaluations.training_active()}


@router.get("/evaluation/readiness")
def readiness(request: Request, project_id: str = "", checkpoint: str = "", zones: str = "",
              _user: dict = Depends(current_user)) -> dict:
    """Whether this checkpoint can be evaluated now (also while a training runs, when it fits), and why not.
    `zones=1`: with a YOLO model finding the zones, which needs a little more memory."""
    result = request.app.state.evaluation_service.readiness(scope(request, project_id), checkpoint, zones in ("1", "true"))
    return {key: result.get(key) for key in ("ready", "reason", "need_mib", "required_mib", "free_mib")}


@router.get("/yolo-models")
def yolo_models(request: Request, project_id: str = "", _user: dict = Depends(current_user)) -> dict:
    """The project's YOLO zone detectors (`yolo_models/*.pt`) and the classes each detects: what post-processing can pick."""
    return {"models": request.app.state.evaluation_service.yolo_models(scope(request, project_id))}


@router.post("/evaluate")
async def evaluate(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    try:
        return {"job": request.app.state.evaluation_service.start(payload, project)}
    except EvaluationConflict as error:
        raise ApiError(409, str(error), extra={"gpu": mask_gpu_report(
            request.app.state.gpu_service.report(fresh=True), access(request))}) from None


@router.post("/evaluation/stop")
async def stop(request: Request, _user: dict = Depends(acting_user)) -> dict:
    await json_object(request)
    current = request.app.state.evaluation_service.current()
    require_job_access(request, (current or {}).get("project"))
    return {"job": await run_in_threadpool(request.app.state.evaluation_service.stop)}


@router.delete("/projects/{project_id}/checkpoints/{checkpoint}/evaluations/{name}")
def delete(project_id: int, checkpoint: str, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Remove a saved evaluation of a checkpoint (administrators)."""
    project = scope(request, project_id)
    return {"ok": True, **request.app.state.evaluation_service.delete_run(project, checkpoint, name)}
