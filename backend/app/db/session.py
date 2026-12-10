"""Database engine, session factory, and schema initialization."""

from collections.abc import Generator
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db.base import Base

settings = get_settings()


def _enable_sqlite_foreign_keys(db_engine: Engine) -> None:
    """Enable foreign key enforcement for every SQLite connection."""

    @event.listens_for(db_engine, "connect")
    def _set_sqlite_pragma(
        dbapi_connection: Any,
        _connection_record: Any,
    ) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
        finally:
            cursor.close()


def create_db_engine(database_url: str) -> Engine:
    """Create a configured SQLAlchemy engine.

    The application and tests both use this factory so SQLite behavior is
    identical in development and test environments.
    """
    connect_args: dict[str, Any] = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False

    db_engine = create_engine(
        database_url,
        connect_args=connect_args,
        pool_pre_ping=True,
    )
    if db_engine.dialect.name == "sqlite":
        _enable_sqlite_foreign_keys(db_engine)
    return db_engine


engine = create_db_engine(settings.database_url)
SessionLocal: sessionmaker[Session] = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a database session and always close it afterwards."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(bind: Engine | None = None) -> None:
    """Create the schema from SQLAlchemy metadata.

    Models are imported here so their tables are registered before metadata
    creation. This metadata-based initializer is intentionally isolated so it
    can be replaced by Alembic migrations in a later phase.
    """
    from app import models  # noqa: F401  pylint: disable=unused-import

    target_engine = bind if bind is not None else engine
    Base.metadata.create_all(bind=target_engine)
