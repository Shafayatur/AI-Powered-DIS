"""Run with: cd backend && uvicorn app.main:app --reload --port 8000"""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, documents, search
from app.api.errors import (
    http_exception_handler,
    processing_error_handler,
    unexpected_error_handler,
    validation_error_handler,
)
from app.config import get_settings
from app.errors import ProcessingError
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    origins = [origin.strip() for origin in settings.cors_origins.split(",") if origin.strip()]

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        configured_key = get_settings().api_key
        if not configured_key or configured_key == "change-me":
            logger.warning("API key is empty or uses the default placeholder.")
        yield

    application = FastAPI(
        title="Document Intelligence API",
        version="1.0.0",
        description="Upload, process, review, and manage invoice documents.",
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["X-API-Key", "Content-Type"],
    )
    application.add_exception_handler(ProcessingError, processing_error_handler)
    application.add_exception_handler(RequestValidationError, validation_error_handler)
    application.add_exception_handler(StarletteHTTPException, http_exception_handler)
    application.add_exception_handler(Exception, unexpected_error_handler)
    application.include_router(admin.router, prefix="/api")
    application.include_router(documents.router, prefix="/api")
    application.include_router(search.router, prefix="/api")
    return application


app = create_app()
