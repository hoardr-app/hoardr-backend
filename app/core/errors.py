"""The API's single error shape (openapi.yaml `Error`):
{"error": {"code", "message", "details"}}."""

import uuid
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


def not_found(what: str) -> AppError:
    # 404 rather than 403 for other users' resources, so ids can't be probed.
    return AppError("not_found", f"{what} not found", status.HTTP_404_NOT_FOUND)


def path_id(raw: str, what: str) -> uuid.UUID:
    """Ids in paths are strings in the contract; anything that isn't one of ours is a 404."""
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise not_found(what) from None


def invalid(message: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError("invalid_request", message, status.HTTP_400_BAD_REQUEST, details)


def conflict(code: str, message: str, details: dict[str, Any] | None = None) -> AppError:
    return AppError(code, message, status.HTTP_409_CONFLICT, details)


def unauthorized(
    code: str = "unauthorized", message: str = "Missing or invalid access token"
) -> AppError:
    return AppError(code, message, status.HTTP_401_UNAUTHORIZED)


def item_in_trade() -> AppError:
    return conflict(
        "item_in_trade",
        "This item is part of an accepted trade — finish or cancel the trade first",
    )


def not_implemented() -> AppError:
    return AppError("not_implemented", "Not implemented yet", status.HTTP_501_NOT_IMPLEMENTED)


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details}}


_HTTP_CODES = {
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, exc.details), exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # The contract uses 400 (not FastAPI's 422) with per-field details.
        details: dict[str, Any] = {}
        for err in exc.errors():
            loc = [str(p) for p in err["loc"] if p not in ("body", "query", "path")]
            details[".".join(loc) or "body"] = err["msg"]
        return JSONResponse(
            error_body("invalid_request", "Request is invalid", details),
            status.HTTP_400_BAD_REQUEST,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        return JSONResponse(error_body(code, str(exc.detail)), exc.status_code, headers=exc.headers)
