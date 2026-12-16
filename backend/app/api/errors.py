"""Consistent HTTP error envelopes for the API."""

import logging

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import ProcessingError

logger = logging.getLogger(__name__)

_STATUS_BY_CODE = {
    "UNSUPPORTED_FILE_TYPE": 415,
    "FILE_TOO_LARGE": 413,
    "EMPTY_FILE": 400,
    "CORRUPTED_FILE": 422,
    "PASSWORD_PROTECTED": 422,
    "NOT_FOUND": 404,
    "JOB_ALREADY_ACTIVE": 409,
    "INVALID_STATE": 409,
    "VERSION_CONFLICT": 409,
    "UNAUTHORIZED": 401,
    "API_KEY_NOT_CONFIGURED": 503,
    "TOO_MANY_FILES": 422,
    "NO_CHANGES": 422,
    "SEARCH_UNAVAILABLE": 503,
    "VALIDATION_ERROR": 422,
}


async def processing_error_handler(
    _request: Request,
    error: ProcessingError,
) -> JSONResponse:
    return JSONResponse(
        status_code=_STATUS_BY_CODE.get(error.code, 400),
        content={"error": error.to_dict()},
    )


async def validation_error_handler(
    _request: Request,
    error: RequestValidationError,
) -> JSONResponse:
    items = []
    for detail in error.errors()[:3]:
        location = ".".join(str(part) for part in detail.get("loc", ()))
        message = str(detail.get("msg", "Invalid value."))
        items.append(f"{location}: {message}" if location else message)
    summary = "; ".join(items) or "The request is invalid."
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": summary,
            }
        },
    )


async def http_exception_handler(
    _request: Request,
    error: StarletteHTTPException,
) -> JSONResponse:
    detail = error.detail if isinstance(error.detail, str) else "The request failed."
    return JSONResponse(
        status_code=error.status_code,
        content={
            "error": {
                "code": "HTTP_ERROR",
                "message": detail,
            }
        },
        headers=error.headers,
    )


async def unexpected_error_handler(
    request: Request,
    error: Exception,
) -> JSONResponse:
    logger.error(
        "Unhandled API exception type=%s path=%s",
        type(error).__name__,
        request.url.path,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": "Something went wrong.",
            }
        },
    )
