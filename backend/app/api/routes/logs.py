"""Reading the log of a project's training run or evaluation (any account that may use the project)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from backend.app.api.dependencies import current_user
from backend.app.api.project_scope import scope

router = APIRouter(prefix="/api/projects/{project_id}", tags=["logs"])


def _answer(request: Request, path, name: str, download: str):
    if download:
        return FileResponse(path, filename=name, media_type="text/plain; charset=utf-8", headers={"Cache-Control": "no-store"})
    return {"name": path.name, **request.app.state.log_service.tail(path)}


@router.get("/runs/{job_id}/log")
def run_log(project_id: int, job_id: str, request: Request, download: str = "", _user: dict = Depends(current_user)):
    """The end of the run's log (`download=1`: the whole file)."""
    path = request.app.state.log_service.run_log(scope(request, project_id), job_id)
    return _answer(request, path, f"{job_id}-{path.name}", download)


@router.get("/evaluations/{evaluation_id}/log")
def evaluation_log(project_id: int, evaluation_id: int, request: Request, download: str = "", _user: dict = Depends(current_user)):
    path = request.app.state.log_service.evaluation_log(scope(request, project_id), evaluation_id)
    return _answer(request, path, f"evaluation-{evaluation_id}-{path.name}", download)
