"""Database schema initialization entry point."""

import argparse

from sqlalchemy import Engine, text

from app.db.base import Base
from app.db import models as _models  # noqa: F401
from app.db.session import get_engine


def init_db(engine: Engine | None = None, *, reset: bool = False) -> None:
    """Ensure the vector extension and application tables exist."""
    database_engine = engine if engine is not None else get_engine()
    with database_engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    if reset:
        Base.metadata.drop_all(bind=database_engine)
    # Alembic migrations are a future improvement.
    Base.metadata.create_all(bind=database_engine)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Initialize the application database.")
    parser.add_argument("--reset", action="store_true", help="Drop and recreate application tables.")
    parser.add_argument("--yes", action="store_true", help="Confirm destructive reset.")
    args = parser.parse_args(argv)
    if args.reset and not args.yes:
        parser.error("--reset is destructive and requires --yes.")
    init_db(reset=args.reset)


if __name__ == "__main__":
    main()
