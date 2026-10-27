"""Unknown API paths: 401 when signed out, 404 when signed in. Registered last."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from backend.app.api.dependencies import acting_user, current_user, json_object
from backend.app.api.errors import ApiError

router = APIRouter()


@router.get("/api/{path:path}", include_in_schema=False)
def unknown_get(path: str, _user: dict = Depends(current_user)) -> None:
    raise ApiError(404, "Not found")


@router.api_route("/api/{path:path}", methods=["POST", "PATCH", "DELETE"], include_in_schema=False)
async def unknown_change(path: str, request: Request, _user: dict = Depends(acting_user)) -> None:
    await json_object(request)
    raise ApiError(404, "Not found")
