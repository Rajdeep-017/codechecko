"""FastAPI application entry point."""

import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from starlette.responses import Response

from app import __version__
from app.api.v1.router import api_router, root_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import engine, init_db

logger = logging.getLogger(__name__)


def _get_request_id(request: Request) -> str:
    """Return a safe request ID, honoring a valid client-supplied value."""
    supplied = request.headers.get("X-Request-ID", "").strip()
    if (
        supplied
        and len(supplied) <= 128
        and all(character.isalnum() or character in {"-", "_", "."} for character in supplied)
    ):
        return supplied
    return uuid.uuid4().hex


def create_app(*, initialize_database: bool = True) -> FastAPI:
    """Build and configure the FastAPI application.

    Tests disable automatic schema creation and override the database
    dependency, ensuring the development database is never modified.
    """
    settings = get_settings()
    configure_logging(settings.debug)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info("Starting %s in %s mode.", settings.app_name, settings.app_env)
        if initialize_database:
            try:
                init_db()
            except Exception:
                logger.exception("Database initialization failed.")
                raise
            logger.info("Database schema is ready.")
        else:
            logger.info("Automatic database initialization is disabled.")

        try:
            yield
        finally:
            engine.dispose()
            logger.info("Database engine disposed; shutting down %s.", settings.app_name)

    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        debug=False,
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.include_router(root_router)
    application.include_router(api_router, prefix="/api/v1")

    @application.middleware("http")
    async def request_logging_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Attach a request ID and log request metadata without its contents."""
        request_id = _get_request_id(request)
        request.state.request_id = request_id
        started_at = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "Unhandled error: %s %s [request_id=%s]",
                request.method,
                request.url.path,
                request_id,
            )
            return JSONResponse(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                content={
                    "detail": "Internal server error.",
                    "request_id": request_id,
                },
                headers={"X-Request-ID": request_id},
            )

        duration_ms = (time.perf_counter() - started_at) * 1000
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "%s %s -> %s (%.2f ms) [request_id=%s]",
            request.method,
            request.url.path,
            response.status_code,
            duration_ms,
            request_id,
        )
        return response

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request,
        _: Exception,
    ) -> JSONResponse:
        """Return a generic error without exposing internal details."""
        request_id = getattr(request.state, "request_id", None) or uuid.uuid4().hex
        logger.exception(
            "Unhandled error: %s %s [request_id=%s]",
            request.method,
            request.url.path,
            request_id,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"detail": "Internal server error.", "request_id": request_id},
            headers={"X-Request-ID": request_id},
        )

    return application


app = create_app()
