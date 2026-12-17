"""Pytest fixtures using an isolated temporary SQLite database."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator
from pathlib import Path

# Configure the application before importing any app modules. The tests use
# an explicit temporary database; this in-memory URL only backs the unused
# module-level engine and guarantees the development database is untouched.
os.environ["APP_NAME"] = "CodePilot"
os.environ["APP_ENV"] = "test"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["GITHUB_WEBHOOK_SECRET"] = "test-webhook-secret-value"
os.environ["WEBHOOK_MAX_PAYLOAD_BYTES"] = "26214400"

import httpx  # noqa: E402
import pytest  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.engine import Engine  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

from app.api.v1.endpoints.github import get_github_service  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.db.session import create_db_engine, get_db, init_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.github_service import GitHubService  # noqa: E402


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
    app: FastAPI,
) -> Generator[TestClient, None, None]:
    """Provide a test client wired to the temporary database."""
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def app(
    session_factory: sessionmaker[Session],
) -> Generator[FastAPI, None, None]:
    """Provide an application whose database is the temporary test database."""
    application = create_app(initialize_database=False)

    def override_get_db() -> Generator[Session, None, None]:
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    application.dependency_overrides[get_db] = override_get_db
    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture(scope="session")
def rsa_key_pair(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, Path]:
    """Generate a temporary RSA key pair for GitHub App JWT tests."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_dir = tmp_path_factory.mktemp("github-app-keys")
    private_key_path = key_dir / "private-key.pem"
    public_key_path = key_dir / "public-key.pem"

    private_key_path.write_bytes(
        private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    public_key_path.write_bytes(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return private_key_path, public_key_path


@pytest.fixture()
def github_settings(rsa_key_pair: tuple[Path, Path]) -> Settings:
    """Settings configured with a temporary GitHub App test key."""
    private_key_path, _ = rsa_key_pair
    return Settings(
        app_name="CodePilot",
        app_env="test",
        debug=False,
        database_url="sqlite:///:memory:",
        github_app_id=123456,
        github_private_key_path=private_key_path,
        github_api_version="2026-03-10",
    )


@pytest.fixture()
def override_github_service(
    app: FastAPI,
    db_session: Session,
    github_settings: Settings,
) -> Callable[[httpx.BaseTransport], GitHubService]:
    """Install a GitHub service backed by a mocked HTTP transport."""

    def install(transport: httpx.BaseTransport) -> GitHubService:
        service = GitHubService(
            db_session,
            settings=github_settings,
            transport=transport,
        )
        app.dependency_overrides[get_github_service] = lambda: service
        return service

    return install


@pytest.fixture()
def webhook_secret(app: FastAPI) -> str:
    """Return the configured test webhook secret for signing payloads."""
    return app.state.settings.github_webhook_secret.get_secret_value()
