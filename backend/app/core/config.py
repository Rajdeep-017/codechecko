"""Application configuration loaded from environment variables and .env."""

from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"
SQLITE_URL_PREFIX = "sqlite:///"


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
