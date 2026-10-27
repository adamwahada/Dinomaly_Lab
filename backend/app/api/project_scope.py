"""The project an asset request works in, and that project's dataset, checkpoint and session services.

Every dataset, checkpoint, session, training and evaluation route names its
project (`project_id`). The services below only see that project's folders,
so a request can never read or write another project's files.
"""

from __future__ import annotations

from fastapi import Request

from backend.app.api.access import access
from backend.app.services.checkpoint_service import CheckpointService
from backend.app.services.dataset_service import DatasetService
from backend.app.services.project_service import ProjectScope, ProjectService
from backend.app.services.session_service import SessionService


def project_service(request: Request) -> ProjectService:
    return request.app.state.project_service


def scope(request: Request, project_id, *, new_assets: bool = False) -> ProjectScope:
    """`new_assets` refuses archived projects (and projects of archived clients)."""
    return project_service(request).scope(project_id, new_assets=new_assets, access=access(request))


def dataset_service(request: Request, project: ProjectScope) -> DatasetService:
    return DatasetService(project.storage.datasets, request.app.state.settings.paths.state / "views")


def checkpoint_service(request: Request, project: ProjectScope) -> CheckpointService:
    storage = project.storage
    return CheckpointService(checkpoints=storage.checkpoints, experiments=storage.experiments,
                             datasets=storage.datasets, state=request.app.state.settings.paths.state)


def session_service(request: Request, project: ProjectScope) -> SessionService:
    state = request.app.state
    storage = project.storage
    return SessionService(state.sessions, project_id=project.id, experiments=storage.experiments,
                          checkpoints=storage.checkpoints, state=state.settings.paths.state,
                          current_job=state.queue_service.current_job)
