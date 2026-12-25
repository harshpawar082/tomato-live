"""One consistent error format for every failure:

    {"error": {"code": "ILLEGAL_TRANSITION", "message": "...", "details": {...}}}
"""

import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("tomato")


class ApiError(Exception):
    """Raise this anywhere in the code to return a clean error response."""

    def __init__(self, status_code, code, message, details=None, headers=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def error_response(status_code, code, message, details=None, headers=None):
    body = {"error": {"code": code, "message": message, "details": details}}
    return JSONResponse(status_code=status_code, content=body, headers=headers)


# Short codes for errors raised by FastAPI itself (unknown route, wrong method, ...).
STATUS_CODE_NAMES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    429: "RATE_LIMITED",
}


def install_error_handlers(app):
    @app.exception_handler(ApiError)
    async def handle_api_error(request: Request, exc: ApiError):
        return error_response(exc.status_code, exc.code, exc.message, exc.details, exc.headers)

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        code = STATUS_CODE_NAMES.get(exc.status_code, "HTTP_ERROR")
        return error_response(exc.status_code, code, str(exc.detail), None, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(request: Request, exc: RequestValidationError):
        problems = []
        for err in exc.errors():
            # err["loc"] looks like ("body", "items", 0, "price"); keep the part after "body".
            parts = []
            for piece in err.get("loc", []):
                if piece in ("body", "query", "path", "header"):
                    continue
                parts.append(str(piece))
            problems.append({"field": ".".join(parts), "message": err.get("msg", "Invalid value")})
        return error_response(400, "VALIDATION_ERROR", "Request body or parameters are invalid", problems)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(500, "INTERNAL_ERROR", "Something went wrong on our side")
