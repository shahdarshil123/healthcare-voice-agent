"""One error format for every endpoint, so the frontend only has to handle one shape:

    {"error": {"code": "service_unavailable", "message": "The assistant is unavailable ...", "request_id": "..."}}

- code:       a short, stable name the frontend can check (it never changes when the wording does).
- message:    a sentence that is safe to show to the user.
- request_id: the same ID as in the server's log lines for this request, so a bug report can be traced.

Our own code raises AppError (or a subclass) for problems the user should hear about. FastAPI's HTTPException
and its validation errors are converted to the same shape, and any unexpected crash becomes a generic 500
whose details go to the log only (never to the user: they could leak internal information).
"""

import logging
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("carevoice.errors")


class AppError(Exception):
    """A problem to report to the user. Subclasses set the HTTP status and the code."""

    status_code = 400
    code = "bad_request"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ServiceUnavailable(AppError):
    """Something we depend on (Ollama, the knowledge base, the database) isn't answering."""

    status_code = 503
    code = "service_unavailable"


def code_for(status_code: int) -> str:
    """A code from the standard HTTP status name: 415 -> "unsupported_media_type"."""
    try:
        return HTTPStatus(status_code).phrase.lower().replace(" ", "_").replace("-", "_")
    except ValueError:
        return "error"


def error_response(request: Request, status_code: int, code: str, message: str, **extra) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None)
    body = {"error": {"code": code, "message": message, "request_id": request_id, **extra}}
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(body, status_code=status_code, headers=headers)


async def handle_app_error(request: Request, error: AppError) -> JSONResponse:
    return error_response(request, error.status_code, error.code, error.message)


async def handle_http_exception(request: Request, error: StarletteHTTPException) -> JSONResponse:
    message = error.detail if isinstance(error.detail, str) else HTTPStatus(error.status_code).phrase
    response = error_response(request, error.status_code, code_for(error.status_code), message)
    if error.headers:  # e.g. "WWW-Authenticate" on a 401
        response.headers.update(error.headers)
    return response


async def handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    """A request with missing or invalid fields. "fields" says which ones, for forms to highlight."""
    fields = [
        {"field": ".".join(str(part) for part in item["loc"] if part != "body"), "message": item["msg"]}
        for item in error.errors()
    ]
    return error_response(request, 422, "validation_error", "Some fields are missing or invalid.", fields=fields)


async def handle_unexpected_error(request: Request, error: Exception) -> JSONResponse:
    logger.exception("unexpected error (request_id=%s)", getattr(request.state, "request_id", None),
                     exc_info=error)
    return error_response(request, 500, "internal_error", "Something went wrong on our side. Please try again.")


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
