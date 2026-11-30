"""AgentDesk Application Configuration."""

from functools import lru_cache
from typing import List, Union
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # General App Config
    APP_NAME: str = "AgentDesk"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    API_V1_PREFIX: str = "/api/v1"
    BACKEND_HOST: str = "0.0.0.0"
    BACKEND_PORT: int = 8000

    # CORS
    CORS_ORIGINS: Union[List[str], str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str) and not v.startswith("["):
            return [i.strip() for i in v.split(",") if i.strip()]
        elif isinstance(v, list):
            return v
        return ["http://localhost:3000", "http://127.0.0.1:3000"]

    # PostgreSQL Database
    POSTGRES_USER: str = "postgres"
    POSTGRES_PASSWORD: str = "postgres"
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5434
    POSTGRES_DB: str = "agentdesk"
    POSTGRES_TEST_DB: str = "agentdesk_test"
    DATABASE_URL: str = ""
    TEST_DATABASE_URL: str = ""

    @property
    def async_database_url(self) -> str:
        """Returns the async SQLAlchemy database URL."""
        if self.ENVIRONMENT == "testing":
            if self.TEST_DATABASE_URL:
                url = self.TEST_DATABASE_URL
                if url.startswith("postgresql://"):
                    return url.replace("postgresql://", "postgresql+asyncpg://", 1)
                return url
            if self.DATABASE_URL:
                from urllib.parse import urlparse
                parsed_path = urlparse(self.DATABASE_URL).path.lstrip("/").lower()
                if "test" in parsed_path and parsed_path not in ("agentdesk", "postgres", "production", "development"):
                    url = self.DATABASE_URL
                    if url.startswith("postgresql://"):
                        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
                    return url
            return (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
                f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_TEST_DB}"
            )

        if self.DATABASE_URL:
            # Normalize to asyncpg driver if standard postgresql:// prefix was provided
            if self.DATABASE_URL.startswith("postgresql://"):
                return self.DATABASE_URL.replace("postgresql://", "postgresql+asyncpg://", 1)
            return self.DATABASE_URL
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
            f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def sync_database_url(self) -> str:
        """Returns the synchronous SQLAlchemy database URL (psycopg2)."""
        if self.ENVIRONMENT == "testing":
            if self.TEST_DATABASE_URL:
                url = self.TEST_DATABASE_URL
                if url.startswith("postgresql+asyncpg://"):
                    return url.replace("postgresql+asyncpg://", "postgresql://", 1)
                return url
            if self.DATABASE_URL:
                from urllib.parse import urlparse
                parsed_path = urlparse(self.DATABASE_URL).path.lstrip("/").lower()
                if "test" in parsed_path and parsed_path not in ("agentdesk", "postgres", "production", "development"):
                    url = self.DATABASE_URL
                    if url.startswith("postgresql+asyncpg://"):
                        return url.replace("postgresql+asyncpg://", "postgresql://", 1)
                    return url
            return (
                f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
                f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_TEST_DB}"
            )

        if self.DATABASE_URL:
            if self.DATABASE_URL.startswith("postgresql+asyncpg://"):
                return self.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
            return self.DATABASE_URL
        return (
            f"postgresql://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}@"
            f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    # Redis Cache & Background Queue
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_URL: str = ""

    @property
    def redis_connection_url(self) -> str:
        """Returns Redis connection URL."""
        if self.REDIS_URL:
            return self.REDIS_URL
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/0"

    # Authentication & Session Management
    SESSION_COOKIE_NAME: str = "agentdesk_session"
    SESSION_EXPIRE_SECONDS: int = 60 * 60 * 24 * 7  # 7 days
    SESSION_COOKIE_SECURE: bool = False
    SESSION_COOKIE_SAMESITE: str = "lax"
    SESSION_COOKIE_HTTPONLY: bool = True

    # Public Web Widget Security (Phase 7 - Step 3)
    WIDGET_TOKEN_SECRET: Union[str, None] = None
    WIDGET_TOKEN_EXPIRE_MINUTES: int = 15

    # Rate Limiting
    AUTH_RATE_LIMIT_LOGIN: int = 10  # Max login attempts per minute per IP
    AUTH_RATE_LIMIT_REGISTER: int = 5  # Max registration attempts per minute per IP

    # Google OAuth
    GOOGLE_CLIENT_ID: Union[str, None] = None
    GOOGLE_CLIENT_SECRET: Union[str, None] = None
    GOOGLE_REDIRECT_URI: Union[str, None] = "http://localhost:8000/api/v1/auth/google/callback"
    FRONTEND_URL: str = "http://localhost:3000"

    # File Storage
    STORAGE_LOCAL_DIR: str = "storage"

    # LLM Provider Configuration
    LLM_PROVIDER: str = "mock"
    GROQ_API_KEY: Union[str, None] = None
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_TIMEOUT_SECONDS: float = 30.0
    GROQ_MAX_RETRIES: int = 2

    # AI Orchestrator Tool Execution Loop Settings (Phase 6C)
    MAX_TOOL_ITERATIONS: int = 3
    MAX_TOTAL_TOOL_CALLS: int = 5


@lru_cache()
def get_settings() -> Settings:
    """Returns cached application settings instance."""
    return Settings()
