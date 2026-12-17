"""Version 1 API routes.

Routes are kept out of ``main.py`` and registered centrally by the API router.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.v1.endpoints.analyses import router as analyses_router
from app.api.v1.endpoints.github import router as github_router
from app.api.v1.endpoints.webhooks import router as webhooks_router
from app.core.config import Settings
from app.db.session import get_db
from app.schemas.health import (
    DatabaseHealthResponse,
    HealthResponse,
    RootResponse,
)

logger = logging.getLogger(__name__)

root_router = APIRouter(tags=["application"])
api_router = APIRouter()
health_router = APIRouter(prefix="/health", tags=["health"])


def _get_settings(request: Request) -> Settings:
    """Read the settings attached to the running application instance."""
    return request.app.state.settings


@root_router.get("/", response_model=RootResponse, summary="Application information")
def read_root(request: Request) -> RootResponse:
    """Return basic information about the application."""
    settings = _get_settings(request)
    return RootResponse(
        application=settings.app_name,
        version=request.app.version,
        environment=settings.app_env,
        docs="/docs",
    )


@health_router.get("", response_model=HealthResponse, summary="Application health")
def health_check(request: Request) -> HealthResponse:
    """Report that the application process is running."""
    settings = _get_settings(request)
    return HealthResponse(
        status="healthy",
        application=settings.app_name,
        environment=settings.app_env,
    )


@health_router.get(
    "/database",
    response_model=DatabaseHealthResponse,
    summary="Database health",
)
def database_health_check(db: Session = Depends(get_db)) -> DatabaseHealthResponse:
    """Verify database connectivity by executing a minimal query."""
    try:
        db.execute(text("SELECT 1")).scalar_one()
    except SQLAlchemyError as exc:
        logger.error("Database health check failed (%s).", exc.__class__.__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from exc

    return DatabaseHealthResponse(status="healthy", database="connected")


api_router.include_router(health_router)
api_router.include_router(github_router)
api_router.include_router(webhooks_router)
api_router.include_router(analyses_router)
