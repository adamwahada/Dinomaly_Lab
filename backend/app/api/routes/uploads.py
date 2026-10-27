"""Dataset uploads into a project: start, one request per file, finish (or abort).

The checks themselves are in services/upload_service.py. Every request names its project
and, like every change, needs a signed-in, same-origin request; an archived project takes
no uploads.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from backend.app.api.dependencies import acting_user, json_object
from backend.app.api.errors import ApiError
from backend.app.api.project_scope import scope
from backend.app.services import upload_service as limits

router = APIRouter(prefix="/api/datasets/upload", tags=["uploads"])


def uploads(request: Request) -> limits.UploadService:
    return request.app.state.upload_service


@router.post("")
async def start(request: Request, user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    token = uploads(request).start(project.storage, str(payload.get("name") or ""), user["id"])
    return {"upload_id": token, "limits": {
        "max_files": limits.MAX_FILES, "max_total_bytes": limits.MAX_TOTAL_BYTES, "max_image_bytes": limits.MAX_IMAGE_BYTES,
        "max_json_bytes": limits.MAX_JSON_BYTES, "image_types": sorted(limits.IMAGE_FORMATS),
    }}


@router.post("/{token}/file")
async def add_file(token: str, request: Request, project_id: str = "", path: str = "",
                   user: dict = Depends(acting_user)) -> dict:
    """The request body is the raw file (application/octet-stream); `path` is its place in the dataset."""
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/octet-stream":
        raise ApiError(415, "Send the file as application/octet-stream.")
    project = scope(request, project_id, new_assets=True)
    declared = request.headers.get("content-length")
    return await uploads(request).add_file(project.storage, token, user["id"], path, request.stream(),
                                           int(declared) if declared and declared.isdigit() else None)


@router.post("/{token}/finish")
async def finish(token: str, request: Request, user: dict = Depends(acting_user)) -> dict:
    payload = await json_object(request)
    project = scope(request, payload.get("project_id"), new_assets=True)
    return {"dataset": uploads(request).finish(project.storage, token, user["id"])}


@router.delete("/{token}")
def abort(token: str, request: Request, project_id: str = "", user: dict = Depends(acting_user)) -> dict:
    uploads(request).abort(scope(request, project_id, new_assets=True).storage, token, user["id"])
    return {"ok": True}
