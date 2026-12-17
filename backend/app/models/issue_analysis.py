"""Issue analysis result database model."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

ANALYSIS_PENDING = "pending"
ANALYSIS_COMPLETED = "completed"
ANALYSIS_FAILED = "failed"

ANALYSIS_STATUSES = frozenset(
    {
        ANALYSIS_PENDING,
        ANALYSIS_COMPLETED,
        ANALYSIS_FAILED,
    }
)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class IssueAnalysis(Base):
    """One read-only issue investigation and its structured findings."""

    __tablename__ = "issue_analyses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed')",
            name="ck_issue_analyses_status",
        ),
        Index(
            "ix_issue_analyses_repository_issue",
            "repository_id",
            "issue_number",
        ),
        Index(
            "ix_issue_analyses_status_created",
            "status",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_new_uuid)
    repository_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    webhook_event_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("webhook_events.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    issue_number: Mapped[int] = mapped_column(Integer, nullable=False)
    issue_title: Mapped[str | None] = mapped_column(String(1_000), nullable=True)
    issue_url: Mapped[str | None] = mapped_column(String(2_000), nullable=True)
    issue_state: Mapped[str | None] = mapped_column(String(64), nullable=True)
    issue_author: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ANALYSIS_PENDING,
        index=True,
    )
    findings_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    input_file_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        index=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
