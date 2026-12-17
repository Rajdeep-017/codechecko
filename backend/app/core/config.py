"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"
SQLITE_URL_PREFIX = "sqlite:///"
MAX_WEBHOOK_PAYLOAD_BYTES = 104_857_600


class Settings(BaseSettings):
    """Central application settings.

    Operating-system environment variables take precedence over values in
    ``backend/.env``. Secrets are represented by ``SecretStr`` so that they
    are not exposed accidentally through logging or serialization.
    """

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "CodePilot"
    app_env: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = True
    database_url: str = "sqlite:///./codepilot.db"
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "openai/gpt-oss-120b"
    groq_timeout_seconds: int = 60
    groq_max_retries: int = 2
    groq_max_input_files: int = 12
    groq_max_file_size_bytes: int = 50_000
    github_app_id: int | None = None
    github_private_key_path: Path | None = None
    github_api_version: str = "2026-03-10"
    github_webhook_secret: SecretStr = SecretStr("")
    github_issue_comments_limit: int = 50
    webhook_max_payload_bytes: int = 26_214_400

    @field_validator("database_url")
    @classmethod
    def resolve_sqlite_url(cls, value: str) -> str:
        """Anchor relative SQLite paths to the backend directory.

        This keeps the application independent of the process working
        directory while preserving absolute and in-memory database URLs.
        """
        if not value.startswith(SQLITE_URL_PREFIX):
            return value

        raw_path = value[len(SQLITE_URL_PREFIX) :]
        if raw_path in {"", ":memory:"} or raw_path.startswith("/"):
            return value

        database_path = Path(raw_path).expanduser()
        if database_path.is_absolute():
            return f"{SQLITE_URL_PREFIX}{database_path.as_posix()}"

        resolved_path = (BACKEND_DIR / database_path).resolve()
        return f"{SQLITE_URL_PREFIX}{resolved_path.as_posix()}"

    @field_validator("github_app_id", mode="before")
    @classmethod
    def parse_github_app_id(cls, value: object) -> object:
        """Treat an empty environment value as an unconfigured App ID."""
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return value

    @field_validator("github_private_key_path", mode="before")
    @classmethod
    def resolve_github_private_key_path(cls, value: object) -> object:
        """Resolve a configured key path against the backend directory."""
        if value is None:
            return None
        raw_path = str(value).strip()
        if not raw_path:
            return None

        private_key_path = Path(raw_path).expanduser()
        if not private_key_path.is_absolute():
            private_key_path = (BACKEND_DIR / private_key_path).resolve()
        return private_key_path

    @field_validator("github_api_version")
    @classmethod
    def validate_github_api_version(cls, value: str) -> str:
        """Ensure the GitHub version header has a value."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("GITHUB_API_VERSION must not be empty.")
        return cleaned

    @field_validator("groq_api_key", mode="before")
    @classmethod
    def normalize_groq_api_key(cls, value: object) -> SecretStr:
        """Keep the Groq key redacted and remove accidental padding."""
        if isinstance(value, SecretStr):
            return value
        if value is None:
            return SecretStr("")
        return SecretStr(str(value).strip())

    @field_validator("groq_model")
    @classmethod
    def validate_groq_model(cls, value: str) -> str:
        """Ensure a model ID is configured without hardcoding one in code."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("GROQ_MODEL must not be empty.")
        return cleaned

    @field_validator("groq_timeout_seconds")
    @classmethod
    def validate_groq_timeout(cls, value: int) -> int:
        """Bound provider timeouts to a sane range."""
        if value < 5 or value > 300:
            raise ValueError("GROQ_TIMEOUT_SECONDS must be between 5 and 300.")
        return value

    @field_validator("groq_max_retries")
    @classmethod
    def validate_groq_retries(cls, value: int) -> int:
        """Bound SDK retries to avoid unbounded request amplification."""
        if value < 0 or value > 5:
            raise ValueError("GROQ_MAX_RETRIES must be between 0 and 5.")
        return value

    @field_validator("groq_max_input_files")
    @classmethod
    def validate_groq_max_input_files(cls, value: int) -> int:
        """Bound how many repository files can enter one prompt."""
        if value < 1 or value > 50:
            raise ValueError("GROQ_MAX_INPUT_FILES must be between 1 and 50.")
        return value

    @field_validator("groq_max_file_size_bytes")
    @classmethod
    def validate_groq_max_file_size(cls, value: int) -> int:
        """Bound each context file to keep prompts and memory predictable."""
        if value < 1_024 or value > 1_000_000:
            raise ValueError(
                "GROQ_MAX_FILE_SIZE_BYTES must be between 1024 and 1000000."
            )
        return value

    @field_validator("github_issue_comments_limit")
    @classmethod
    def validate_issue_comments_limit(cls, value: int) -> int:
        """Bound how many issue comments are included in one analysis."""
        if value < 0 or value > 100:
            raise ValueError("GITHUB_ISSUE_COMMENTS_LIMIT must be between 0 and 100.")
        return value

    @field_validator("github_webhook_secret", mode="before")
    @classmethod
    def normalize_github_webhook_secret(cls, value: object) -> SecretStr:
        """Keep the webhook secret redacted and remove accidental padding."""
        if isinstance(value, SecretStr):
            return value
        if value is None:
            return SecretStr("")
        return SecretStr(str(value).strip())

    @field_validator("webhook_max_payload_bytes")
    @classmethod
    def validate_webhook_payload_size(cls, value: int) -> int:
        """Bound webhook body buffering to a safe configurable maximum."""
        if value < 1:
            raise ValueError("WEBHOOK_MAX_PAYLOAD_BYTES must be positive.")
        if value > MAX_WEBHOOK_PAYLOAD_BYTES:
            raise ValueError(
                "WEBHOOK_MAX_PAYLOAD_BYTES must not exceed "
                f"{MAX_WEBHOOK_PAYLOAD_BYTES}."
            )
        return value

    @model_validator(mode="after")
    def validate_production_settings(self) -> Self:
        """Fail fast when production is selected without required settings."""
        if self.app_env == "production":
            if self.debug:
                raise ValueError("DEBUG must be false when APP_ENV=production.")
            if not self.groq_api_key.get_secret_value().strip():
                raise ValueError("GROQ_API_KEY must be set when APP_ENV=production.")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings instance."""
    return Settings()
