"""Fixtures shared by the PostgreSQL-backed API integration tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.deps import embedder_dependency, session_dependency, settings_dependency
from app.config import Settings
from app.db.models import Base
from app.main import create_app
from app.search.fakes import FakeEmbedder


@pytest.fixture
def client(db_engine, tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        database_url=str(db_engine.url),
        api_key="test-key",
        upload_dir=tmp_path / "uploads",
        max_upload_mb=1,
        max_files_per_request=3,
        gemini_api_key="x",
        gemini_model="x",
    )
    application = create_app()
    application.dependency_overrides[settings_dependency] = lambda: settings
    application.dependency_overrides[embedder_dependency] = lambda: FakeEmbedder(dim=384)

    def test_session_dependency() -> Iterator[Session]:
        session = Session(db_engine, expire_on_commit=False)
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    application.dependency_overrides[session_dependency] = test_session_dependency
    try:
        with TestClient(application, raise_server_exceptions=False) as test_client:
            yield test_client
    finally:
        application.dependency_overrides.clear()
        names = ", ".join(
            db_engine.dialect.identifier_preparer.quote(table.name)
            for table in Base.metadata.sorted_tables
        )
        with db_engine.begin() as connection:
            connection.execute(
                text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE")
            )


@pytest.fixture
def headers() -> dict[str, str]:
    return {"X-API-Key": "test-key"}
