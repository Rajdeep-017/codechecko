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
from app.integrations.github.auth import GitHubAuthError, GitHubConfigurationError
from app.integrations.github.client import GitHubAPIError, GitHubErrorCategory
from app.services.github_service import (
    GitHubServiceError,
    InstallationNotFoundError,
    InstallationSuspendedError,
    InvalidRepositoryPathError,
    RepositoryInactiveError,
    RepositoryNotFoundError,
)
from app.services.ai.analysis_service import (
    AnalysisNotFoundError,
    AnalysisServiceError,
    AnalysisStorageError,
    AnalysisValidationError,
)
from app.services.ai.base import (
    AIConfigurationError,
    AIInvalidResponseError,
    AINetworkError,
    AIProviderError,
    AIProviderRequestError,
    AIRateLimitError,
    AITimeoutError,
)
from app.services.webhook_service import (
    WebhookEventNotFoundError,
    WebhookServiceError,
    WebhookStorageError,
)

logger = logging.getLogger(__name__)

GITHUB_ERROR_RESPONSES: dict[GitHubErrorCategory, tuple[int, str]] = {
    GitHubErrorCategory.UNAUTHORIZED: (
        502,
        "GitHub authentication failed.",
    ),
    GitHubErrorCategory.FORBIDDEN: (502, "GitHub denied the request."),
    GitHubErrorCategory.NOT_FOUND: (404, "GitHub resource not found."),
    GitHubErrorCategory.UNPROCESSABLE: (422, "GitHub rejected the request."),
    GitHubErrorCategory.RATE_LIMITED: (429, "GitHub rate limit exceeded."),
    GitHubErrorCategory.SERVER_ERROR: (502, "GitHub API is unavailable."),
    GitHubErrorCategory.NETWORK: (502, "GitHub API could not be reached."),
    GitHubErrorCategory.INVALID_RESPONSE: (
        502,
        "GitHub returned an invalid response.",
    ),
    GitHubErrorCategory.REQUEST_FAILED: (502, "GitHub API request failed."),
}

GITHUB_SERVICE_ERROR_RESPONSES: dict[type[GitHubServiceError], tuple[int, str]] = {
    InstallationNotFoundError: (404, "GitHub installation not found."),
    InstallationSuspendedError: (409, "GitHub installation is not active."),
    RepositoryNotFoundError: (404, "Repository not found."),
    RepositoryInactiveError: (409, "Repository is not active."),
    InvalidRepositoryPathError: (400, "Invalid repository path."),
}

WEBHOOK_SERVICE_ERROR_RESPONSES: dict[type[WebhookServiceError], tuple[int, str]] = {
    WebhookEventNotFoundError: (404, "Webhook event not found."),
    WebhookStorageError: (500, "Webhook event could not be stored."),
}

ANALYSIS_SERVICE_ERROR_RESPONSES: dict[
    type[AnalysisServiceError], tuple[int, str]
] = {
    AnalysisNotFoundError: (404, "Analysis not found."),
    AnalysisValidationError: (422, "Analysis request is not supported."),
    AnalysisStorageError: (500, "Analysis could not be stored."),
}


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

    @application.exception_handler(GitHubConfigurationError)
    async def github_configuration_error_handler(
        request: Request,
        _: GitHubConfigurationError,
    ) -> JSONResponse:
        """Report missing or invalid GitHub App configuration safely."""
        logger.error(
            "GitHub App configuration error: %s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "GitHub App is not configured correctly."},
        )

    @application.exception_handler(GitHubAuthError)
    async def github_auth_error_handler(
        request: Request,
        _: GitHubAuthError,
    ) -> JSONResponse:
        """Report GitHub authentication failures without credentials."""
        logger.warning(
            "GitHub authentication failure: %s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": "GitHub authentication failed."},
        )

    @application.exception_handler(GitHubAPIError)
    async def github_api_error_handler(
        request: Request,
        exc: GitHubAPIError,
    ) -> JSONResponse:
        """Map GitHub API failures to safe API responses."""
        response_status, detail = GITHUB_ERROR_RESPONSES[exc.category]
        headers: dict[str, str] = {}
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
        logger.warning(
            "GitHub API error: category=%s status=%s path=%s [request_id=%s]",
            exc.category.value,
            exc.status_code,
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=response_status,
            content={"detail": detail},
            headers=headers,
        )

    @application.exception_handler(GitHubServiceError)
    async def github_service_error_handler(
        request: Request,
        exc: GitHubServiceError,
    ) -> JSONResponse:
        """Map GitHub business-rule failures to safe API responses."""
        response_status, detail = GITHUB_SERVICE_ERROR_RESPONSES.get(
            type(exc),
            (400, "GitHub request could not be completed."),
        )
        logger.info(
            "GitHub service error: %s path=%s [request_id=%s]",
            type(exc).__name__,
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=response_status,
            content={"detail": detail},
        )

    @application.exception_handler(WebhookServiceError)
    async def webhook_service_error_handler(
        request: Request,
        exc: WebhookServiceError,
    ) -> JSONResponse:
        """Map webhook business-rule failures to safe API responses."""
        response_status, detail = WEBHOOK_SERVICE_ERROR_RESPONSES.get(
            type(exc),
            (400, "Webhook request could not be completed."),
        )
        logger.info(
            "Webhook service error: %s path=%s [request_id=%s]",
            type(exc).__name__,
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=response_status,
            content={"detail": detail},
        )

    @application.exception_handler(AnalysisServiceError)
    async def analysis_service_error_handler(
        request: Request,
        exc: AnalysisServiceError,
    ) -> JSONResponse:
        """Map analysis business-rule failures to safe API responses."""
        response_status, detail = ANALYSIS_SERVICE_ERROR_RESPONSES.get(
            type(exc),
            (400, "Analysis request could not be completed."),
        )
        logger.info(
            "Analysis service error: %s path=%s [request_id=%s]",
            type(exc).__name__,
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=response_status,
            content={"detail": detail},
        )

    @application.exception_handler(AIConfigurationError)
    async def ai_configuration_error_handler(
        request: Request,
        _: AIConfigurationError,
    ) -> JSONResponse:
        """Report a missing or rejected AI provider configuration safely."""
        logger.error(
            "AI provider configuration error: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": "AI provider is not configured correctly."},
        )

    @application.exception_handler(AIRateLimitError)
    async def ai_rate_limit_error_handler(
        request: Request,
        exc: AIRateLimitError,
    ) -> JSONResponse:
        """Report AI provider rate limits with a safe retry hint."""
        headers: dict[str, str] = {}
        if exc.retry_after is not None:
            headers["Retry-After"] = str(exc.retry_after)
        logger.warning(
            "AI provider rate limit: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"detail": "AI provider rate limit exceeded."},
            headers=headers,
        )

    @application.exception_handler(AITimeoutError)
    async def ai_timeout_error_handler(
        request: Request,
        _: AITimeoutError,
    ) -> JSONResponse:
        """Report AI provider timeouts without internal details."""
        logger.warning(
            "AI provider timeout: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            content={"detail": "AI provider timed out."},
        )

    @application.exception_handler(AINetworkError)
    async def ai_network_error_handler(
        request: Request,
        _: AINetworkError,
    ) -> JSONResponse:
        """Report AI provider connectivity failures safely."""
        logger.warning(
            "AI provider network error: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": "AI provider could not be reached."},
        )

    @application.exception_handler(AIInvalidResponseError)
    async def ai_invalid_response_error_handler(
        request: Request,
        _: AIInvalidResponseError,
    ) -> JSONResponse:
        """Report unusable AI output without echoing it."""
        logger.warning(
            "AI provider invalid response: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": "AI provider returned an invalid response."},
        )

    @application.exception_handler(AIProviderRequestError)
    async def ai_provider_request_error_handler(
        request: Request,
        _: AIProviderRequestError,
    ) -> JSONResponse:
        """Report AI provider request failures without provider details."""
        logger.warning(
            "AI provider request failed: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": "AI provider request failed."},
        )

    @application.exception_handler(AIProviderError)
    async def ai_provider_error_handler(
        request: Request,
        _: AIProviderError,
    ) -> JSONResponse:
        """Fallback mapping for any remaining AI provider failure."""
        logger.warning(
            "AI provider error: path=%s [request_id=%s]",
            request.url.path,
            getattr(request.state, "request_id", "unknown"),
        )
        return JSONResponse(
            status_code=status.HTTP_502_BAD_GATEWAY,
            content={"detail": "AI provider request failed."},
        )

    return application


app = create_app()
