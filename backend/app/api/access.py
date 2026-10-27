"""The signed-in account's access, for routes that show or change things across projects."""

from __future__ import annotations

from fastapi import Request

from backend.app.api.dependencies import signed_in
from backend.app.api.errors import ApiError
from backend.app.services.access_service import Access


def access(request: Request) -> Access:
    """What the signed-in account is kept away from (looked up once per request)."""
    cached = getattr(request.state, "access", None)
    if cached is None:
        cached = request.app.state.access_service.for_user(signed_in(request).user)
        request.state.access = cached
    return cached


def require_unrestricted(request: Request, what: str) -> None:
    """For actions on the whole queue, which would also touch projects the account cannot see."""
    if not access(request).unrestricted:
        raise ApiError(403, f"{what} needs access to every project, which this account does not have.",
                       extra={"code": "ACCESS_DENIED"})


def require_job_access(request: Request, project: dict | None) -> None:
    if not access(request).allows_ref(project):
        raise ApiError(403, "You do not have access to this project.", extra={"code": "ACCESS_DENIED"})


def mask_gpu_report(report: dict, view: Access) -> dict:
    """Hide which dataset of a project the account cannot see a process is working on."""
    if view.unrestricted:
        return report
    hidden = False

    def clean(process: dict) -> dict:
        nonlocal hidden
        if view.hides_path(process.get("dataset_path")) or view.hides_path(process.get("dataset")):
            hidden = True
            return {**process, "dataset": "another project", "dataset_path": "another project"}
        return process

    masked = {**report, "processes": [clean(item) for item in report.get("processes", [])]}
    readiness = report.get("readiness")
    if readiness:
        masked["readiness"] = mask_readiness(readiness, view)
    return masked


def mask_readiness(readiness: dict, view: Access) -> dict:
    if view.unrestricted:
        return readiness
    blockers, hidden = [], False
    for item in readiness.get("blockers", []):
        if view.hides_path(item.get("dataset_path")):
            hidden = True
            item = {**item, "dataset": "another project", "dataset_path": "another project"}
        blockers.append(item)
    reason = "GPU is in use by another project's job." if hidden else readiness.get("reason")
    return {**readiness, "blockers": blockers, "reason": reason}


def visible_snapshot(snapshot: dict, view: Access) -> dict:
    """The queue as this account may see it: other projects' waiting jobs and running job are left out."""
    if view.unrestricted:
        return snapshot
    active = snapshot.get("active")
    return {**snapshot,
            "jobs": [job for job in snapshot.get("jobs", []) if view.allows_ref(job.get("project"))],
            "active": active if active is None or view.allows_ref(active.get("project")) else None,
            "readiness": mask_readiness(snapshot.get("readiness") or {}, view)}


def visible_job_response(response: dict, view: Access) -> dict:
    """A training response ({job, queue, ...}) with other projects' jobs left out."""
    if view.unrestricted:
        return response
    out = dict(response)
    if isinstance(out.get("job"), dict) and not view.allows_ref(out["job"].get("project")):
        out["job"] = None
    if isinstance(out.get("queue"), dict):
        out["queue"] = visible_snapshot(out["queue"], view)
    return out
