"""Training queue: list, reorder, cancel, and freeze jobs or the whole queue."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from backend.app.api.access import access, require_job_access, require_unrestricted, visible_snapshot
from backend.app.api.dependencies import acting_user, current_user, json_object

router = APIRouter(prefix="/api/queue", tags=["queue"])


async def _payload(request: Request) -> dict:
    return await json_object(request)


def _visible(request: Request, snapshot: dict) -> dict:
    return visible_snapshot(snapshot, access(request))


def _job_access(request: Request, job_id: str) -> None:
    require_job_access(request, request.app.state.queue_service.project_of_job(job_id))


@router.get("")
def snapshot(request: Request, _user: dict = Depends(current_user)) -> dict:
    return _visible(request, request.app.state.queue_service.snapshot())


@router.post("/reorder")
async def reorder(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await _payload(request)
    ids = payload.get("job_ids") or payload.get("ids") or []
    if not isinstance(ids, list):
        raise ValueError("Send the waiting job ids in order.")
    require_unrestricted(request, "Reordering the queue")
    return _visible(request, request.app.state.queue_service.reorder([str(item) for item in ids]))


@router.post("/cancel")
async def cancel(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await _payload(request)
    _job_access(request, str(payload.get("id") or ""))
    return _visible(request, request.app.state.queue_service.cancel(str(payload.get("id") or "")))


@router.post("/freeze-job")
async def freeze_job(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await _payload(request)
    _job_access(request, str(payload.get("id") or ""))
    return _visible(request, request.app.state.queue_service.set_job_frozen(str(payload.get("id") or ""), True))


@router.post("/unfreeze-job")
async def unfreeze_job(request: Request, _user: dict = Depends(acting_user)) -> dict:
    payload = await _payload(request)
    _job_access(request, str(payload.get("id") or ""))
    return _visible(request, request.app.state.queue_service.set_job_frozen(str(payload.get("id") or ""), False))


@router.post("/freeze")
async def freeze(request: Request, _user: dict = Depends(acting_user)) -> dict:
    await _payload(request)
    require_unrestricted(request, "Freezing the whole queue")
    return _visible(request, request.app.state.queue_service.set_frozen(True))


@router.post("/unfreeze")
async def unfreeze(request: Request, _user: dict = Depends(acting_user)) -> dict:
    await _payload(request)
    require_unrestricted(request, "Resuming the whole queue")
    return _visible(request, request.app.state.queue_service.set_frozen(False))
