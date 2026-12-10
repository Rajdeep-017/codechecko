"""Tests for database sessions and the User model."""

from uuid import UUID

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.user import User


def test_schema_is_initialized(db_engine: Engine) -> None:
    assert inspect(db_engine).has_table("users")


def test_database_session_creation(db_session: Session) -> None:
    result = db_session.execute(text("SELECT 1")).scalar_one()

    assert result == 1


def test_sqlite_foreign_keys_are_enabled(db_session: Session) -> None:
    result = db_session.execute(text("PRAGMA foreign_keys")).scalar_one()

    assert result == 1


def test_user_model_creation(db_session: Session) -> None:
    user = User(email="engineer@example.com")
    db_session.add(user)
    db_session.commit()

    stored_user = db_session.get(User, user.id)
    assert stored_user is not None
    assert stored_user.email == "engineer@example.com"
    assert stored_user.created_at is not None
    assert UUID(stored_user.id).version == 4


def test_duplicate_email_is_rejected(db_session: Session) -> None:
    db_session.add(User(email="duplicate@example.com"))
    db_session.commit()

    db_session.add(User(email="duplicate@example.com"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    user_count = db_session.execute(select(func.count()).select_from(User)).scalar_one()
    assert user_count == 1
