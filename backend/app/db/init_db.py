"""Database schema initialization entry point."""

from sqlalchemy import Engine, text

from app.db.base import Base
from app.db import models as _models  # noqa: F401
from app.db.session import get_engine


def init_db(engine: Engine | None = None) -> None:
    """Ensure the vector extension and application tables exist."""
    database_engine = engine if engine is not None else get_engine()
    with database_engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    # Alembic migrations are a future improvement.
    Base.metadata.create_all(bind=database_engine)


def main() -> None:
    init_db()


if __name__ == "__main__":
    main()
