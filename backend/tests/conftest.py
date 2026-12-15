from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.init_db import init_db
from app.db.models import Base


@pytest.fixture(scope="session")
def db_engine() -> Iterator[Engine]:
    configured_url = make_url(get_settings().database_url)
    test_url = configured_url.set(database="docintel_test")
    admin_url = configured_url.set(database="postgres")

    admin_engine: Engine | None = None
    test_engine: Engine | None = None
    try:
        admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin_engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": "docintel_test"},
            ).scalar_one_or_none()
            if exists is None:
                connection.exec_driver_sql("CREATE DATABASE docintel_test")

        test_engine = create_engine(test_url, pool_pre_ping=True)
        Base.metadata.drop_all(bind=test_engine)
        init_db(test_engine)
    except OperationalError as error:
        if test_engine is not None:
            test_engine.dispose()
        if admin_engine is not None:
            admin_engine.dispose()
        pytest.skip(f"PostgreSQL test database is unavailable: {error}")

    try:
        yield test_engine
    finally:
        test_engine.dispose()
        if admin_engine is not None:
            admin_engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    session = Session(db_engine, expire_on_commit=False)
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        names = ", ".join(
            db_engine.dialect.identifier_preparer.quote(table.name)
            for table in Base.metadata.sorted_tables
        )
        with db_engine.begin() as connection:
            connection.execute(
                text(f"TRUNCATE TABLE {names} RESTART IDENTITY CASCADE")
            )
