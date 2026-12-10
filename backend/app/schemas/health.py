"""Pydantic response schemas for application and health endpoints."""

from typing import Literal

from pydantic import BaseModel


class RootResponse(BaseModel):
    """Basic information about the running application."""

    application: str
    version: str
    environment: str
    status: Literal["running"] = "running"
    docs: str


class HealthResponse(BaseModel):
    """Application liveness response."""

    status: Literal["healthy"]
    application: str
    environment: str


class DatabaseHealthResponse(BaseModel):
    """Database connectivity response."""

    status: Literal["healthy"]
    database: Literal["connected"]
