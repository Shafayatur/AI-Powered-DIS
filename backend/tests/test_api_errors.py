import asyncio

import pytest
from fastapi import Request

from app.api.errors import processing_error_handler
from app.errors import ProcessingError


@pytest.mark.parametrize(
    ("code", "expected_status"),
    [
        ("UNSUPPORTED_FILE_TYPE", 415),
        ("FILE_TOO_LARGE", 413),
        ("EMPTY_FILE", 400),
        ("CORRUPTED_FILE", 422),
        ("PASSWORD_PROTECTED", 422),
        ("NOT_FOUND", 404),
        ("JOB_ALREADY_ACTIVE", 409),
        ("INVALID_STATE", 409),
        ("VERSION_CONFLICT", 409),
        ("UNAUTHORIZED", 401),
        ("API_KEY_NOT_CONFIGURED", 503),
        ("TOO_MANY_FILES", 422),
        ("NO_CHANGES", 422),
        ("SEARCH_UNAVAILABLE", 503),
        ("VALIDATION_ERROR", 422),
    ],
)
def test_processing_error_http_status_mapping(
    code: str,
    expected_status: int,
) -> None:
    request = Request({"type": "http", "method": "GET", "path": "/"})
    response = asyncio.run(
        processing_error_handler(
            request,
            ProcessingError(code, "Expected test error."),
        )
    )

    assert response.status_code == expected_status
