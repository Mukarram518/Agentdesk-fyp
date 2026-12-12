"""AgentDesk Application Configuration."""

from functools import lru_cache
from typing import List, Union
from pydantic import Field, SecretStr, field_validator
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
    WIDGET_CORS_MAX_AGE_SECONDS: int = Field(default=600, gt=0)

    # Internal Server-to-Server Widget Config Security (Phase 7B.1.4)
    INTERNAL_WIDGET_CONFIG_SECRET: Union[SecretStr, None] = None

    # Appointment Booking Confirmation Binding Security (Phase 9 Step 3)
    BOOKING_CONFIRMATION_HMAC_SECRET: Union[SecretStr, None] = None
    BOOKING_PROPOSAL_TTL_SECONDS: int = Field(default=900, gt=0)

    # Rate Limiting
    AUTH_RATE_LIMIT_LOGIN: int = 10  # Max login attempts per minute per IP
    AUTH_RATE_LIMIT_REGISTER: int = 5  # Max registration attempts per minute per IP
    WIDGET_SESSION_RATE_LIMIT_IP: int = Field(default=10, gt=0)
    WIDGET_SESSION_RATE_LIMIT_WIDGET: int = Field(default=30, gt=0)
    WIDGET_SESSION_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    WIDGET_EMBED_CONFIG_RATE_LIMIT_IP: int = Field(default=60, gt=0)
    WIDGET_EMBED_CONFIG_RATE_LIMIT_WIDGET: int = Field(default=120, gt=0)
    WIDGET_EMBED_CONFIG_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WIDGET: int = Field(default=120, gt=0)
    INTERNAL_WIDGET_CONFIG_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    CHAT_RATE_LIMIT_IP_BURST: int = Field(default=5, gt=0)
    CHAT_RATE_LIMIT_BURST_WINDOW_SECONDS: int = Field(default=10, gt=0)
    CHAT_RATE_LIMIT_IP_SUSTAINED: int = Field(default=20, gt=0)
    CHAT_RATE_LIMIT_BUSINESS_SUSTAINED: int = Field(default=120, gt=0)
    CHAT_RATE_LIMIT_ORIGIN_SUSTAINED: int = Field(default=60, gt=0)
    CHAT_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    CHAT_PREVIEW_RATE_LIMIT_IP: int = Field(default=15, gt=0)
    CHAT_PREVIEW_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    CHAT_PREVIEW_RATE_LIMIT_BUSINESS: int = Field(default=30, gt=0)
    CHAT_PREVIEW_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    LEAD_EXPORT_RATE_LIMIT_USER: int = Field(default=5, gt=0)
    LEAD_EXPORT_RATE_LIMIT_BUSINESS: int = Field(default=15, gt=0)
    LEAD_EXPORT_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    WHATSAPP_WEBHOOK_RATE_LIMIT_IP: int = Field(default=300, gt=0)
    WHATSAPP_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=20, gt=0)
    WHATSAPP_INTEGRATION_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    VOICE_SESSION_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    VOICE_SESSION_RATE_LIMIT_BUSINESS: int = Field(default=30, gt=0)
    VOICE_SESSION_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    TRUSTED_PROXY_IPS: Union[List[str], str] = []  # Explicit proxy IPs/CIDRs allowed to supply X-Forwarded-For

    @field_validator("TRUSTED_PROXY_IPS", mode="before")
    @classmethod
    def assemble_trusted_proxy_ips(cls, v: Union[str, List[str], None]) -> List[str]:
        if isinstance(v, str):
            stripped = v.strip()
            if not stripped:
                return []
            if not stripped.startswith("["):
                return [i.strip() for i in stripped.split(",") if i.strip()]
            import json
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(i).strip() for i in parsed if str(i).strip()]
            except Exception:
                return [i.strip() for i in stripped.split(",") if i.strip()]
        elif isinstance(v, list):
            return [str(i).strip() for i in v if str(i).strip()]
        return []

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

    # Email Notification Provider Settings (Phase 8.4)
    EMAIL_PROVIDER: str = "mock"
    EMAIL_FROM: Union[str, None] = None
    EMAIL_SMTP_HOST: Union[str, None] = None
    EMAIL_SMTP_PORT: int = 587
    EMAIL_SMTP_USERNAME: Union[str, None] = None
    EMAIL_SMTP_PASSWORD: Union[SecretStr, None] = None
    EMAIL_SMTP_USE_TLS: bool = True
    EMAIL_SMTP_USE_SSL: bool = False
    EMAIL_TIMEOUT_SECONDS: float = 15.0

    # Integration Secret Encryption & Google Calendar Configuration (Phase 10 Step 1)
    ENCRYPTION_KEY: Union[SecretStr, None] = None
    CALENDAR_PROVIDER: str = "mock"
    GOOGLE_CALENDAR_REDIRECT_URI: Union[str, None] = (
        "http://localhost:8000/api/v1/integrations/google-calendar/callback"
    )
    GOOGLE_CALENDAR_TIMEOUT_SECONDS: float = Field(default=8.0, gt=0.0, le=60.0)

    # WhatsApp Business Cloud API Configuration (Phase 11 Stage 1)
    WHATSAPP_PROVIDER: str = "mock"
    WHATSAPP_APP_SECRET: Union[SecretStr, None] = None
    WHATSAPP_VERIFY_TOKEN: Union[SecretStr, None] = None
    WHATSAPP_API_VERSION: str = "v27.0"
    WHATSAPP_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0.0, le=60.0)

    # Voice Agent STT/TTS & WebSocket Simulator Configuration (Phase 12 Stage 1)
    STT_PROVIDER: str = "mock"
    DEEPGRAM_API_KEY: Union[SecretStr, None] = None
    DEEPGRAM_MODEL: str = "nova-2"
    DEEPGRAM_BASE_URL: str = "https://api.deepgram.com"
    DEEPGRAM_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0.0, le=60.0)

    TTS_PROVIDER: str = "mock"
    ELEVENLABS_API_KEY: Union[SecretStr, None] = None
    ELEVENLABS_MODEL_ID: str = "eleven_multilingual_v2"
    ELEVENLABS_DEFAULT_VOICE_ID: str = "21m00Tcm4TlvDq8ikWAM"
    ELEVENLABS_BASE_URL: str = "https://api.elevenlabs.io"
    ELEVENLABS_TIMEOUT_SECONDS: float = Field(default=15.0, gt=0.0, le=60.0)

    VOICE_WS_TOKEN_SECRET: Union[SecretStr, None] = None
    VOICE_WS_TOKEN_EXPIRE_SECONDS: int = Field(default=120, gt=0, le=900)
    VOICE_WS_MAX_DURATION_SECONDS: int = Field(default=600, gt=0, le=3600)
    VOICE_WS_IDLE_TIMEOUT_SECONDS: int = Field(default=60, gt=0, le=600)
    VOICE_WS_MAX_MESSAGE_BYTES: int = Field(default=65536, gt=0, le=1048576)
    VOICE_WS_MAX_AUDIO_BYTES_PER_SESSION: int = Field(default=10_485_760, gt=0)
    VOICE_WS_MAX_CONCURRENT_SESSIONS_PER_BUSINESS: int = Field(default=5, gt=0, le=100)

    @field_validator("ENCRYPTION_KEY", mode="before")
    @classmethod
    def validate_encryption_key(
        cls, v: Union[str, SecretStr, None]
    ) -> Union[SecretStr, None]:
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        if not raw.strip():
            return None
        from app.core.encryption import EncryptionConfigurationError, parse_encryption_key

        try:
            parse_encryption_key(raw)
        except EncryptionConfigurationError as exc:
            raise ValueError(str(exc)) from exc
        return v if isinstance(v, SecretStr) else SecretStr(raw.strip())

    @field_validator("CALENDAR_PROVIDER", mode="before")
    @classmethod
    def validate_calendar_provider(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("CALENDAR_PROVIDER must be 'mock' or 'google'")
        normalized = v.strip().lower()
        if normalized not in ("mock", "google"):
            raise ValueError("CALENDAR_PROVIDER must be 'mock' or 'google'")
        return normalized

    @field_validator("GOOGLE_CALENDAR_REDIRECT_URI", mode="before")
    @classmethod
    def validate_google_calendar_redirect_uri(
        cls, v: Union[str, None]
    ) -> Union[str, None]:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("GOOGLE_CALENDAR_REDIRECT_URI must be a string")
        cleaned = v.strip()
        if not cleaned:
            return None
        if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
            raise ValueError(
                "GOOGLE_CALENDAR_REDIRECT_URI must start with http:// or https://"
            )
        return cleaned

    @field_validator("WHATSAPP_PROVIDER", mode="before")
    @classmethod
    def validate_whatsapp_provider(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("WHATSAPP_PROVIDER must be 'mock' or 'meta'")
        normalized = v.strip().lower()
        if normalized not in ("mock", "meta"):
            raise ValueError("WHATSAPP_PROVIDER must be 'mock' or 'meta'")
        return normalized

    @field_validator("WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", mode="before")
    @classmethod
    def validate_optional_whatsapp_secrets(
        cls, v: Union[str, SecretStr, None]
    ) -> Union[SecretStr, None]:
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        cleaned = raw.strip()
        if not cleaned:
            return None
        return v if isinstance(v, SecretStr) else SecretStr(cleaned)

    @field_validator("WHATSAPP_API_VERSION", mode="before")
    @classmethod
    def validate_whatsapp_api_version(cls, v: str) -> str:
        import re

        if not isinstance(v, str) or not v.strip():
            raise ValueError("WHATSAPP_API_VERSION must be in format 'v<major>.<minor>' (e.g. 'v27.0')")
        cleaned = v.strip()
        if not re.fullmatch(r"v\d+\.\d+", cleaned):
            raise ValueError("WHATSAPP_API_VERSION must be in format 'v<major>.<minor>' (e.g. 'v27.0')")
        return cleaned

    @field_validator("STT_PROVIDER", mode="before")
    @classmethod
    def validate_stt_provider(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("STT_PROVIDER must be 'mock' or 'deepgram'")
        normalized = v.strip().lower()
        if normalized not in ("mock", "deepgram"):
            raise ValueError("STT_PROVIDER must be 'mock' or 'deepgram'")
        return normalized

    @field_validator("TTS_PROVIDER", mode="before")
    @classmethod
    def validate_tts_provider(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("TTS_PROVIDER must be 'mock' or 'elevenlabs'")
        normalized = v.strip().lower()
        if normalized not in ("mock", "elevenlabs"):
            raise ValueError("TTS_PROVIDER must be 'mock' or 'elevenlabs'")
        return normalized

    @field_validator("DEEPGRAM_API_KEY", "ELEVENLABS_API_KEY", "VOICE_WS_TOKEN_SECRET", mode="before")
    @classmethod
    def validate_optional_voice_secrets(
        cls, v: Union[str, SecretStr, None]
    ) -> Union[SecretStr, None]:
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        cleaned = raw.strip()
        if not cleaned:
            return None
        return v if isinstance(v, SecretStr) else SecretStr(cleaned)

    @field_validator("ELEVENLABS_DEFAULT_VOICE_ID", mode="before")
    @classmethod
    def validate_default_voice_id(cls, v: str) -> str:
        from app.core.voice_security import normalize_and_validate_voice_id

        normalized = normalize_and_validate_voice_id(v)
        if not normalized:
            raise ValueError("ELEVENLABS_DEFAULT_VOICE_ID cannot be empty.")
        return normalized


@lru_cache()
def get_settings() -> Settings:
    """Returns cached application settings instance."""
    return Settings()
