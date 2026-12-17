"""Validated input and output contracts for issue analysis."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class IssueCommentSnapshot(BaseModel):
    """One issue comment included in the analysis context."""

    author: str | None = None
    body: str = ""
    created_at: str | None = None
    url: str | None = None


class IssueSnapshot(BaseModel):
    """Normalized issue data retrieved from GitHub for one analysis."""

    number: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=1_000)
    body: str = ""
    state: str = Field(min_length=1, max_length=64)
    labels: list[str] = Field(default_factory=list)
    url: str = Field(min_length=1, max_length=2_000)
    author: str | None = None
    comments: list[IssueCommentSnapshot] = Field(default_factory=list)
    is_pull_request: bool = False


class ContextFile(BaseModel):
    """One repository file supplied to the model as read-only context."""

    path: str = Field(min_length=1, max_length=1_024)
    size: int = Field(ge=0)
    sha: str | None = None
    content: str


class AnalysisRequest(BaseModel):
    """Everything the provider may use to investigate one issue."""

    repository_full_name: str = Field(min_length=1, max_length=511)
    issue: IssueSnapshot
    files: list[ContextFile] = Field(default_factory=list)


class IssueFindings(BaseModel):
    """Structured technical findings produced by the model."""

    summary: str = Field(min_length=1, max_length=4_000)
    root_cause: str = Field(min_length=1, max_length=8_000)
    affected_components: list[str] = Field(default_factory=list, max_length=20)
    relevant_files: list[str] = Field(default_factory=list, max_length=30)
    proposed_approach: str = Field(min_length=1, max_length=8_000)
    risks: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(ge=0.0, le=1.0)
    missing_information: list[str] = Field(default_factory=list, max_length=20)

    @field_validator(
        "affected_components",
        "relevant_files",
        "risks",
        "missing_information",
    )
    @classmethod
    def normalize_string_list(cls, values: list[str]) -> list[str]:
        """Trim, bound, and drop empty values from model-generated lists."""
        normalized: list[str] = []
        seen: set[str] = set()
        for value in values:
            if not isinstance(value, str):
                continue
            cleaned = value.strip()
            if not cleaned or len(cleaned) > 1_000 or "\x00" in cleaned:
                continue
            if cleaned in seen:
                continue
            seen.add(cleaned)
            normalized.append(cleaned)
        return normalized

    @field_validator("summary", "root_cause", "proposed_approach")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        """Trim model text and reject empty or NUL-containing values."""
        cleaned = value.strip()
        if not cleaned or "\x00" in cleaned:
            raise ValueError("Model text must be non-empty and contain no NUL bytes.")
        return cleaned
