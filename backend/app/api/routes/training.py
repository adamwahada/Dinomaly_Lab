"""Training defaults, start, current job, stop, delete, and GPU status."""

from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, Request

from backend.app.api.access import access, mask_gpu_report, require_job_access, visible_job_response
from backend.app.api.dependencies import acting_user, current_user, json_object
from backend.app.api.project_scope import scope

router = APIRouter(prefix="/api", tags=["training"])


@router.get("/defaults")
def defaults(request: Request, project_id: str = "", _user: dict = Depends(current_user)) -> dict:
    """Training options, plus the project's folders when a project is named."""
    training = request.app.state.settings.training
    response = {
        "defaults": training.defaults.model_dump(),
        "families": {name: family.model_dump() for name, family in training.families.items()},
        "sizes": training.sizes,
        "input_modes": training.input_modes,
        "dataset_root": None,
        "checkpoint_root": None,
    }
    if project_id:
        project = scope(request, project_id)
        response.update(project=project.summary(), dataset_root=str(project.storage.datasets),
                        checkpoint_root=str(project.storage.checkpoints))
    return response


@router.get("/training/estimate")
def estimate(request: Request, family: str = "", size: str = "", image_size: str = "", crop_size: str = "",
             batch_size: str = "", _user: dict = Depends(current_user)) -> dict:
    """What a run with these settings needs on the GPU, whether it fits, and the largest batch that does."""
    training = request.app.state.settings.training
    defaults = training.defaults
    family = family or defaults.family
    size = size or defaults.size
    if family not in training.families or size not in training.sizes:
        raise ValueError("Choose a backbone and a size.")
    try:
        crop = int(crop_size or defaults.crop_size)
        batch = int(batch_size or defaults.batch_size)
    except ValueError:
        raise ValueError("The crop size and the batch size are whole numbers.") from None
    if crop < 1 or not 1 <= batch <= 4096:
        raise ValueError("The crop size and the batch size must be at least 1.")
    config = {"backbone": training.families[family].pattern.format(size=size), "crop_size": crop, "batch_size": batch}
    return {"backbone": config["backbone"], **request.app.state.gpu_service.fit_check(config)}


@router.get("/gpu")
def gpu(request: Request, fresh: str = "0", _user: dict = Depends(current_user)) -> dict:
    report = dict(request.app.state.gpu_service.report(fresh=fresh == "1"))
    report["readiness"] = request.app.state.gpu_service.readiness()
    return mask_gpu_report(report, access(request))


@router.get("/job")
def job(request: Request, _user: dict = Depends(current_user)) -> dict:
    queue = request.app.state.queue_service
    return visible_job_response({"job": queue.current_job(), "queue": queue.snapshot()}, access(request))


@router.post("/train")
async def train(request: Request, user: dict = Depends(acting_user)) -> dict:
    """Queue a run in a project: its dataset, experiment folder and checkpoint all stay in that project."""
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    return visible_job_response(request.app.state.queue_service.enqueue(payload, user, project), access(request))


@router.post("/stop")
async def stop(request: Request, _user: dict = Depends(acting_user)) -> dict:
    await json_object(request)
    queue = request.app.state.queue_service
    current = queue.current_job()
    require_job_access(request, (current or {}).get("project"))
    # With the runner service a stop waits for it to confirm: off the event loop.
    stopped = await run_in_threadpool(queue.stop)
    return visible_job_response({"job": stopped, "queue": queue.snapshot()}, access(request))


@router.post("/delete")
async def delete(request: Request, _user: dict = Depends(acting_user)) -> dict:
    queue = request.app.state.queue_service
    current = queue.current_job()
    require_job_access(request, (current or {}).get("project"))
    result = await run_in_threadpool(queue.delete_experiment, await json_object(request))
    result["queue"] = queue.snapshot()
    return visible_job_response(result, access(request))
