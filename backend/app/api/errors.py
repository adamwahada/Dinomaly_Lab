"""Error responses in the legacy dashboard's shape: {"error": message}, plus a
stable "code" where the page needs to tell refusals apart."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from backend.app.services.account_service import AccountError
from backend.app.services.project_service import ProjectError


class ApiError(Exception):
    def __init__(self, status: int, message: str, headers: dict[str, str] | None = None,
                 extra: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}
        self.extra = extra or {}


def error_response(status: int, message: str, headers: dict[str, str] | None = None,
                   extra: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": message, **(extra or {})}, status_code=status, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(_request: Request, error: ApiError) -> JSONResponse:
        return error_response(error.status, error.message, error.headers, error.extra)

    @app.exception_handler(AccountError)
    async def account_error(_request: Request, error: AccountError) -> JSONResponse:
        return error_response(error.status, error.message, extra={"code": error.code})

    @app.exception_handler(ProjectError)
    async def project_error(_request: Request, error: ProjectError) -> JSONResponse:
        return error_response(error.status, error.message, extra={"code": error.code})

    # The legacy dashboard answers any failed request with 400 and the message.
    for kind in (ValueError, LookupError, OSError, TypeError, RuntimeError, ArithmeticError):
        @app.exception_handler(kind)
        async def bad_request(_request: Request, error: Exception) -> JSONResponse:
            return error_response(400, str(error))
