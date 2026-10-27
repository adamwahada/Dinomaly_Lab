"""Deleting and renaming a project's datasets, checkpoints, sessions and run records (administrators only).

Each route names the project, so the usual access check applies too. Deleting files is permanent;
what is in use by a running or waiting run is refused (see services/asset_service.py).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from backend.app.api.dependencies import acting_admin, json_object
from backend.app.api.project_scope import scope

router = APIRouter(prefix="/api/projects/{project_id}", tags=["assets"])


def assets(request: Request):
    return request.app.state.asset_service


@router.delete("/datasets/{name}")
def delete_dataset(project_id: int, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    return {"ok": True, **assets(request).delete_dataset(scope(request, project_id), name)}


@router.delete("/checkpoints/{name}")
def delete_checkpoint(project_id: int, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    return {"ok": True, **assets(request).delete_checkpoint(scope(request, project_id), name)}


@router.delete("/sessions/{name}")
def delete_session(project_id: int, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    return {"ok": True, **assets(request).delete_session(scope(request, project_id), name)}


@router.delete("/runs/{job_id}")
def delete_run(project_id: int, job_id: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    return {"ok": True, **assets(request).delete_run(scope(request, project_id), job_id)}


@router.delete("/evaluations/{evaluation_id}")
def delete_evaluation(project_id: int, evaluation_id: int, request: Request,
                      _admin: dict = Depends(acting_admin)) -> dict:
    return {"ok": True, **assets(request).delete_evaluation(scope(request, project_id), evaluation_id)}


@router.post("/datasets/{name}/rename")
async def rename_dataset(project_id: int, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Give a dataset another name; every run, session, checkpoint detail and evaluation that names it follows."""
    payload = await json_object(request)
    return {"ok": True, **await run_in_threadpool(
        request.app.state.rename_service.rename_dataset, scope(request, project_id), name, payload.get("new_name"))}


@router.post("/checkpoints/{name}/rename")
async def rename_checkpoint(project_id: int, name: str, request: Request, _admin: dict = Depends(acting_admin)) -> dict:
    """Give a checkpoint another name; every run, session and evaluation that names it follows."""
    payload = await json_object(request)
    return {"ok": True, **await run_in_threadpool(
        request.app.state.rename_service.rename_checkpoint, scope(request, project_id), name, payload.get("new_name"))}
