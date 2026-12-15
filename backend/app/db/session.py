"""Lazy SQLAlchemy engine and session utilities."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings

SessionLocal = sessionmaker(expire_on_commit=False, class_=Session)


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Create the process-wide engine on first use."""
    return create_engine(get_settings().database_url, pool_pre_ping=True)


@contextmanager
def get_session() -> Iterator[Session]:
    """Yield a session, committing on success and rolling back on errors."""
    session = SessionLocal(bind=get_engine())
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def session_dependency() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a transaction-scoped session."""
    with get_session() as session:
        yield session
