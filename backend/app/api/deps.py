"""Shared dependency injection for API routes."""

import hmac
from collections.abc import Generator
from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.errors import ProcessingError
from app.db.session import get_session
from app.search.embedder import Embedder, get_embedder


def settings_dependency() -> Settings:
    return get_settings()


def embedder_dependency() -> Embedder | None:
    return get_embedder()


def require_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    settings: Settings = Depends(settings_dependency),
) -> None:
    if not settings.api_key:
        raise ProcessingError(
            "API_KEY_NOT_CONFIGURED",
            "The API key is not configured on this server.",
        )
    if x_api_key is None or not hmac.compare_digest(
        x_api_key.encode("utf-8"),
        settings.api_key.encode("utf-8"),
    ):
        raise ProcessingError("UNAUTHORIZED", "A valid API key is required.")


def session_dependency() -> Generator[Session, None, None]:
    with get_session() as session:
        yield session
