"""Pytest fixtures using an isolated temporary SQLite database."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

# Configure the application before importing any app modules. The tests use
# an explicit temporary database; this in-memory URL only backs the unused
# module-level engine and guarantees the development database is untouched.
os.environ["APP_NAME"] = "CodePilot"
os.environ["APP_ENV"] = "test"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.db.session import create_db_engine, get_db, init_db  # noqa: E402
from app.main import create_app  # noqa: E402


@pytest.fixture()
def db_engine(tmp_path: Path) -> Generator[Engine, None, None]:
    """Create a temporary, file-backed SQLite database for one test."""
    database_path = tmp_path / "codepilot_test.db"
    test_engine = create_db_engine(f"sqlite:///{database_path.as_posix()}")
    init_db(bind=test_engine)
    try:
        yield test_engine
    finally:
        test_engine.dispose()


@pytest.fixture()
def session_factory(db_engine: Engine) -> sessionmaker[Session]:
    """Create sessionmakers bound only to the test engine."""
    return sessionmaker(
        bind=db_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


@pytest.fixture()
def db_session(
    session_factory: sessionmaker[Session],
) -> Generator[Session, None, None]:
    """Provide a database session that is always closed after the test."""
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(
    session_factory: sessionmaker[Session],
) -> Generator[TestClient, None, None]:
    """Provide a test client wired to the temporary database."""
    application = create_app(initialize_database=False)

    def override_get_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(application) as test_client:
            yield test_client
    finally:
        application.dependency_overrides.clear()
