"""AgentDesk Application Configuration."""

from functools import lru_cache
import hmac
from typing import Any, List, Union
from urllib.parse import urlparse
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_DEFAULT_PASSWORDS = frozenset({"", "postgres", "password", "admin", "changeme", "root", "secret"})
_LOCAL_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})
_MIN_SIGNING_SECRET_LENGTH = 32


def unwrap_secret(value: Union[SecretStr, str, None]) -> str:
    """Safely extracts a stripped plaintext string from SecretStr, str, or None."""
    if isinstance(value, SecretStr):
        return value.get_secret_value().strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _is_https_non_local_url(raw_url: str) -> bool:
    """Returns True when URL uses https:// and does not target localhost/loopback."""
    cleaned = (raw_url or "").strip()
    if not cleaned.lower().startswith("https://"):
        return False
    parsed = urlparse(cleaned)
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or hostname in _LOCAL_HOSTNAMES:
        return False
    return True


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
    POSTGRES_PASSWORD: SecretStr = SecretStr("postgres")
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5434
    POSTGRES_DB: str = "agentdesk"
    POSTGRES_TEST_DB: str = "agentdesk_test"
    DATABASE_URL: Union[SecretStr, None] = None
    TEST_DATABASE_URL: Union[SecretStr, None] = None

    @property
    def async_database_url(self) -> str:
        """Returns the async SQLAlchemy database URL."""
        test_db_url = unwrap_secret(self.TEST_DATABASE_URL)
        db_url = unwrap_secret(self.DATABASE_URL)
        pg_password = unwrap_secret(self.POSTGRES_PASSWORD)

        if self.ENVIRONMENT == "testing":
            if test_db_url:
                if test_db_url.startswith("postgresql://"):
                    return test_db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
                return test_db_url
            if db_url:
                parsed_path = urlparse(db_url).path.lstrip("/").lower()
                if "test" in parsed_path and parsed_path not in ("agentdesk", "postgres", "production", "development"):
                    if db_url.startswith("postgresql://"):
                        return db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
                    return db_url
            return (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:{pg_password}@"
                f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_TEST_DB}"
            )

        if db_url:
            # Normalize to asyncpg driver if standard postgresql:// prefix was provided
            if db_url.startswith("postgresql://"):
                return db_url.replace("postgresql://", "postgresql+asyncpg://", 1)
            return db_url
        return (
            f"postgresql+asyncpg://{self.POSTGRES_USER}:{pg_password}@"
            f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    @property
    def sync_database_url(self) -> str:
        """Returns the synchronous SQLAlchemy database URL (psycopg2)."""
        test_db_url = unwrap_secret(self.TEST_DATABASE_URL)
        db_url = unwrap_secret(self.DATABASE_URL)
        pg_password = unwrap_secret(self.POSTGRES_PASSWORD)

        if self.ENVIRONMENT == "testing":
            if test_db_url:
                if test_db_url.startswith("postgresql+asyncpg://"):
                    return test_db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
                return test_db_url
            if db_url:
                parsed_path = urlparse(db_url).path.lstrip("/").lower()
                if "test" in parsed_path and parsed_path not in ("agentdesk", "postgres", "production", "development"):
                    if db_url.startswith("postgresql+asyncpg://"):
                        return db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
                    return db_url
            return (
                f"postgresql://{self.POSTGRES_USER}:{pg_password}@"
                f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_TEST_DB}"
            )

        if db_url:
            if db_url.startswith("postgresql+asyncpg://"):
                return db_url.replace("postgresql+asyncpg://", "postgresql://", 1)
            return db_url
        return (
            f"postgresql://{self.POSTGRES_USER}:{pg_password}@"
            f"{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
        )

    # Redis Cache & Background Queue
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_URL: Union[SecretStr, None] = None

    @property
    def redis_connection_url(self) -> str:
        """Returns Redis connection URL."""
        redis_url = unwrap_secret(self.REDIS_URL)
        if redis_url:
            return redis_url
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/0"

    # Authentication & Session Management
    SESSION_COOKIE_NAME: str = "agentdesk_session"
    SESSION_EXPIRE_SECONDS: int = 60 * 60 * 24 * 7  # 7 days
    SESSION_COOKIE_SECURE: bool = False
    SESSION_COOKIE_SAMESITE: str = "lax"
    SESSION_COOKIE_HTTPONLY: bool = True

    # Signup Email Verification & Password Reset
    EMAIL_VERIFICATION_EXPIRE_SECONDS: int = Field(default=600, gt=0)
    EMAIL_VERIFICATION_MAX_ATTEMPTS: int = Field(default=5, gt=0)
    EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS: int = Field(default=60, ge=0)
    PASSWORD_RESET_EXPIRE_SECONDS: int = Field(default=900, gt=0)
    FORGOT_PASSWORD_MIN_RESPONSE_SECONDS: float = Field(default=0.10, ge=0.0, le=1.0)

    # Global Request Body Size Limits (Phase 16 Stage 1 + Stage 3)
    MAX_JSON_REQUEST_BODY_BYTES: int = Field(default=1_048_576, gt=0)
    MAX_CHAT_REQUEST_BODY_BYTES: int = Field(default=16_384, gt=0)
    MAX_UPLOAD_MULTIPART_BODY_BYTES: int = Field(default=6_291_456, gt=0)
    CHAT_MAX_TURNS_PER_CONVERSATION: int = Field(default=100, gt=0)

    # Public Web Widget Security (Phase 7 - Step 3)
    WIDGET_TOKEN_SECRET: Union[SecretStr, None] = None
    WIDGET_TOKEN_EXPIRE_MINUTES: int = 15
    WIDGET_CORS_MAX_AGE_SECONDS: int = Field(default=600, gt=0)

    # Internal Server-to-Server Widget Config Security (Phase 7B.1.4)
    INTERNAL_WIDGET_CONFIG_SECRET: Union[SecretStr, None] = None

    # Appointment Booking Confirmation Binding Security (Phase 9 Step 3)
    BOOKING_CONFIRMATION_HMAC_SECRET: Union[SecretStr, None] = None
    BOOKING_PROPOSAL_TTL_SECONDS: int = Field(default=900, gt=0)

    # Rate Limiting
    AUTH_RATE_LIMIT_LOGIN: int = 10  # Max login attempts per minute per IP
    AUTH_RATE_LIMIT_LOGIN_ACCOUNT: int = Field(default=10, gt=0)
    AUTH_RATE_LIMIT_REGISTER: int = 5  # Max registration attempts per minute per IP
    AUTH_RATE_LIMIT_VERIFY_EMAIL_IP: int = Field(default=20, gt=0)
    AUTH_RATE_LIMIT_VERIFY_EMAIL_ACCOUNT: int = Field(default=10, gt=0)
    AUTH_RATE_LIMIT_RESEND_VERIFICATION_IP: int = Field(default=10, gt=0)
    AUTH_RATE_LIMIT_RESEND_VERIFICATION_ACCOUNT: int = Field(default=5, gt=0)
    AUTH_RATE_LIMIT_FORGOT_PASSWORD_IP: int = Field(default=10, gt=0)
    AUTH_RATE_LIMIT_FORGOT_PASSWORD_ACCOUNT: int = Field(default=5, gt=0)
    AUTH_RATE_LIMIT_RESET_PASSWORD_IP: int = Field(default=10, gt=0)
    AUTH_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    AUTH_RATE_LIMIT_OAUTH_IP: int = Field(default=30, gt=0)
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
    WHATSAPP_WEBHOOK_VERIFY_RATE_LIMIT_IP: int = Field(default=30, gt=0)
    WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    WHATSAPP_INTEGRATION_STATUS_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    WHATSAPP_INTEGRATION_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=20, gt=0)
    WHATSAPP_INTEGRATION_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    VOICE_SESSION_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    VOICE_SESSION_RATE_LIMIT_BUSINESS: int = Field(default=30, gt=0)
    VOICE_SESSION_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
    VOICE_WS_HANDSHAKE_RATE_LIMIT_IP: int = Field(default=30, gt=0)
    VOICE_WS_MAX_FRAMES_PER_SECOND: int = Field(default=50, gt=0)
    VOICE_WS_MAX_TURNS_PER_MINUTE: int = Field(default=12, gt=0)
    VOICE_WS_MAX_TURNS_PER_SESSION: int = Field(default=40, gt=0)
    GOOGLE_CALENDAR_STATUS_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    GOOGLE_CALENDAR_STATUS_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    GOOGLE_CALENDAR_MUTATION_RATE_LIMIT_USER: int = Field(default=15, gt=0)
    GOOGLE_CALENDAR_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=30, gt=0)
    GOOGLE_CALENDAR_CALLBACK_RATE_LIMIT_IP: int = Field(default=30, gt=0)
    KNOWLEDGE_UPLOAD_RATE_LIMIT_USER: int = Field(default=15, gt=0)
    KNOWLEDGE_UPLOAD_RATE_LIMIT_BUSINESS: int = Field(default=30, gt=0)
    KNOWLEDGE_SEARCH_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    KNOWLEDGE_SEARCH_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    KNOWLEDGE_MUTATION_RATE_LIMIT_USER: int = Field(default=30, gt=0)
    KNOWLEDGE_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=60, gt=0)
    ANALYTICS_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    ANALYTICS_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    APPOINTMENT_READ_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    APPOINTMENT_READ_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    APPOINTMENT_MUTATION_RATE_LIMIT_USER: int = Field(default=30, gt=0)
    APPOINTMENT_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=60, gt=0)
    BUSINESS_CREATE_RATE_LIMIT_USER: int = Field(default=10, gt=0)
    BUSINESS_MUTATION_RATE_LIMIT_USER: int = Field(default=30, gt=0)
    BUSINESS_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=60, gt=0)
    NOTIFICATION_READ_RATE_LIMIT_USER: int = Field(default=120, gt=0)
    NOTIFICATION_READ_RATE_LIMIT_BUSINESS: int = Field(default=240, gt=0)
    NOTIFICATION_MUTATION_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    NOTIFICATION_MUTATION_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    SEARCH_RATE_LIMIT_USER: int = Field(default=60, gt=0)
    SEARCH_RATE_LIMIT_BUSINESS: int = Field(default=120, gt=0)
    GENERAL_RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60, gt=0)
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
    GOOGLE_CLIENT_SECRET: Union[SecretStr, None] = None
    GOOGLE_REDIRECT_URI: Union[str, None] = "http://localhost:8000/api/v1/auth/google/callback"
    FRONTEND_URL: str = "http://localhost:3000"

    # File Storage
    STORAGE_LOCAL_DIR: str = "storage"

    # LLM Provider Configuration
    LLM_PROVIDER: str = "mock"
    GROQ_API_KEY: Union[SecretStr, None] = None
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    GROQ_TIMEOUT_SECONDS: float = 30.0
    GROQ_MAX_RETRIES: int = 2

    # AI Orchestrator Tool Execution Loop Settings (Phase 6C)
    MAX_TOOL_ITERATIONS: int = 3
    MAX_TOTAL_TOOL_CALLS: int = 5

    # Email Notification & Auth Verification Provider Settings
    EMAIL_PROVIDER: str = "console"
    EMAIL_FROM: Union[str, None] = None
    EMAIL_SMTP_HOST: Union[str, None] = None
    EMAIL_SMTP_PORT: int = 587
    EMAIL_SMTP_USERNAME: Union[str, None] = None
    EMAIL_SMTP_PASSWORD: Union[SecretStr, None] = None
    EMAIL_SMTP_USE_TLS: bool = True
    EMAIL_SMTP_USE_SSL: bool = False
    EMAIL_TIMEOUT_SECONDS: float = 15.0

    # Optional SMS Notification Provider Settings (Phase 17 Stage 2)
    SMS_PROVIDER: str = "console"
    TWILIO_ACCOUNT_SID: Union[SecretStr, None] = None
    TWILIO_AUTH_TOKEN: Union[SecretStr, None] = None
    TWILIO_FROM_NUMBER: Union[str, None] = None
    SMS_TIMEOUT_SECONDS: float = Field(default=10.0, gt=0.0, le=60.0)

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

    @field_validator("POSTGRES_PASSWORD", mode="before")
    @classmethod
    def validate_postgres_password(
        cls, v: Any
    ) -> SecretStr:
        if isinstance(v, SecretStr):
            return v
        if v is None:
            return SecretStr("")
        return SecretStr(str(v))

    @field_validator(
        "DATABASE_URL",
        "TEST_DATABASE_URL",
        "REDIS_URL",
        "WIDGET_TOKEN_SECRET",
        "GOOGLE_CLIENT_SECRET",
        "GROQ_API_KEY",
        "TWILIO_ACCOUNT_SID",
        "TWILIO_AUTH_TOKEN",
        mode="before",
    )
    @classmethod
    def validate_optional_secret_fields(
        cls, v: Union[str, SecretStr, None]
    ) -> Union[SecretStr, None]:
        if v is None:
            return None
        raw = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
        cleaned = raw.strip()
        if not cleaned:
            return None
        return v if isinstance(v, SecretStr) else SecretStr(cleaned)

    @field_validator("SMS_PROVIDER", mode="before")
    @classmethod
    def validate_sms_provider(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("SMS_PROVIDER must be 'mock', 'console', or 'twilio'")
        normalized = v.strip().lower()
        if normalized not in ("mock", "console", "twilio"):
            raise ValueError("SMS_PROVIDER must be 'mock', 'console', or 'twilio'")
        return normalized

    @field_validator("ELEVENLABS_DEFAULT_VOICE_ID", mode="before")
    @classmethod
    def validate_default_voice_id(cls, v: str) -> str:
        from app.core.voice_security import normalize_and_validate_voice_id

        normalized = normalize_and_validate_voice_id(v)
        if not normalized:
            raise ValueError("ELEVENLABS_DEFAULT_VOICE_ID cannot be empty.")
        return normalized

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        """Fails fast if production environment starts with insecure defaults or missing secrets."""
        if (self.ENVIRONMENT or "").strip().lower() != "production":
            return self

        violations: List[str] = []

        if self.DEBUG:
            violations.append("DEBUG must be False in production.")

        if not self.SESSION_COOKIE_SECURE:
            violations.append("SESSION_COOKIE_SECURE must be True in production.")

        if not _is_https_non_local_url(self.FRONTEND_URL):
            violations.append("FRONTEND_URL must be a non-local https:// URL in production.")

        cors_origins = list(self.CORS_ORIGINS or [])
        if not cors_origins:
            violations.append("CORS_ORIGINS must define at least one https:// origin in production.")
        else:
            for origin in cors_origins:
                if (origin or "").strip() == "*" or not _is_https_non_local_url(str(origin)):
                    violations.append(
                        "All CORS_ORIGINS entries must be non-local https:// origins (no '*') in production."
                    )
                    break

        if self.GOOGLE_REDIRECT_URI and not _is_https_non_local_url(self.GOOGLE_REDIRECT_URI):
            violations.append("GOOGLE_REDIRECT_URI must be a non-local https:// URL in production.")

        if self.GOOGLE_CALENDAR_REDIRECT_URI and not _is_https_non_local_url(
            self.GOOGLE_CALENDAR_REDIRECT_URI
        ):
            violations.append(
                "GOOGLE_CALENDAR_REDIRECT_URI must be a non-local https:// URL in production."
            )

        db_url = unwrap_secret(self.DATABASE_URL)
        if db_url:
            parsed_db = urlparse(db_url)
            parsed_pw = (parsed_db.password or "").strip().lower()
            if parsed_pw in _WEAK_DEFAULT_PASSWORDS:
                violations.append("DATABASE_URL must not use empty or default database credentials in production.")
        else:
            pg_pw = unwrap_secret(self.POSTGRES_PASSWORD).lower()
            if pg_pw in _WEAK_DEFAULT_PASSWORDS:
                violations.append("POSTGRES_PASSWORD must not be empty or a default password in production.")

        for field_name in (
            "WIDGET_TOKEN_SECRET",
            "INTERNAL_WIDGET_CONFIG_SECRET",
            "BOOKING_CONFIRMATION_HMAC_SECRET",
            "VOICE_WS_TOKEN_SECRET",
        ):
            secret_val = unwrap_secret(getattr(self, field_name, None))
            if len(secret_val) < _MIN_SIGNING_SECRET_LENGTH:
                violations.append(
                    f"{field_name} must be configured and at least {_MIN_SIGNING_SECRET_LENGTH} characters in production."
                )

        widget_secret_val = unwrap_secret(getattr(self, "WIDGET_TOKEN_SECRET", None))
        voice_secret_val = unwrap_secret(getattr(self, "VOICE_WS_TOKEN_SECRET", None))
        if (
            widget_secret_val
            and voice_secret_val
            and hmac.compare_digest(widget_secret_val, voice_secret_val)
        ):
            violations.append(
                "VOICE_WS_TOKEN_SECRET must be distinct from WIDGET_TOKEN_SECRET in production."
            )

        if not unwrap_secret(self.ENCRYPTION_KEY):
            violations.append("ENCRYPTION_KEY must be configured in production.")

        if (self.LLM_PROVIDER or "").strip().lower() == "groq" and not unwrap_secret(self.GROQ_API_KEY):
            violations.append("GROQ_API_KEY is required when LLM_PROVIDER=groq in production.")

        if (self.WHATSAPP_PROVIDER or "").strip().lower() == "meta":
            if not unwrap_secret(self.WHATSAPP_APP_SECRET) or not unwrap_secret(
                self.WHATSAPP_VERIFY_TOKEN
            ):
                violations.append(
                    "WHATSAPP_APP_SECRET and WHATSAPP_VERIFY_TOKEN are required when WHATSAPP_PROVIDER=meta in production."
                )

        if (self.STT_PROVIDER or "").strip().lower() == "deepgram" and not unwrap_secret(
            self.DEEPGRAM_API_KEY
        ):
            violations.append("DEEPGRAM_API_KEY is required when STT_PROVIDER=deepgram in production.")

        if (self.TTS_PROVIDER or "").strip().lower() == "elevenlabs" and not unwrap_secret(
            self.ELEVENLABS_API_KEY
        ):
            violations.append(
                "ELEVENLABS_API_KEY is required when TTS_PROVIDER=elevenlabs in production."
            )

        if (self.CALENDAR_PROVIDER or "").strip().lower() == "google":
            if not (self.GOOGLE_CLIENT_ID or "").strip() or not unwrap_secret(
                self.GOOGLE_CLIENT_SECRET
            ):
                violations.append(
                    "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required when CALENDAR_PROVIDER=google in production."
                )

        if (self.SMS_PROVIDER or "").strip().lower() == "twilio":
            if (
                not unwrap_secret(self.TWILIO_ACCOUNT_SID)
                or not unwrap_secret(self.TWILIO_AUTH_TOKEN)
                or not (self.TWILIO_FROM_NUMBER or "").strip()
            ):
                violations.append(
                    "TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, and TWILIO_FROM_NUMBER are required when SMS_PROVIDER=twilio in production."
                )

        if violations:
            raise ValueError("Invalid production security configuration: " + " ".join(violations))

        return self


@lru_cache()
def get_settings() -> Settings:
    """Returns cached application settings instance."""
    return Settings()
