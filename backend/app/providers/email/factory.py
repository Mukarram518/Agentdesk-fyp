"""Email provider factory driven strictly by backend configuration (Phase 8.4)."""

from typing import Any, Dict, Optional

from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.providers.email.base import EmailConfigurationError, EmailProvider
from app.providers.email.console_provider import ConsoleEmailProvider
from app.providers.email.mock_provider import MockEmailProvider
from app.providers.email.smtp_provider import SMTPEmailProvider

SUPPORTED_EMAIL_PROVIDERS = ("mock", "console", "smtp")
PRODUCTION_ALLOWED_EMAIL_PROVIDERS = ("smtp",)

_EMAIL_PROVIDER_CACHE: Dict[str, EmailProvider] = {}


def _extract_secret(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


def get_email_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> EmailProvider:
    """Initializes the configured EmailProvider adapter ('mock', 'console', or 'smtp').

    Security & Environment Rules:
    - In `ENVIRONMENT='testing'` without an explicit override, defaults to `'mock'`.
    - In `ENVIRONMENT='production'`, `'mock'` and `'console'` are strictly forbidden;
      only approved production adapters (`'smtp'`) with valid configuration are allowed.
    - Never includes credentials in errors or logs.
    """
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "EMAIL_PROVIDER", "")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise EmailConfigurationError(
            f"Invalid EMAIL_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_EMAIL_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_EMAIL_PROVIDERS:
        raise EmailConfigurationError(
            f"Unsupported EMAIL_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_EMAIL_PROVIDERS)}.",
            provider_name=selected,
        )

    if env_name == "production" and selected not in PRODUCTION_ALLOWED_EMAIL_PROVIDERS:
        raise EmailConfigurationError(
            f"Email provider '{selected}' is forbidden in production. "
            f"Configure an approved production provider: {', '.join(PRODUCTION_ALLOWED_EMAIL_PROVIDERS)}.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _EMAIL_PROVIDER_CACHE:
        return _EMAIL_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in ("should_fail", "failure_message")
            if k in kwargs
        }
        provider: EmailProvider = MockEmailProvider(**mock_kwargs)
    elif selected == "console":
        provider = ConsoleEmailProvider(environment=env_name)
    else:
        smtp_password = (
            kwargs["password"]
            if "password" in kwargs
            else _extract_secret(getattr(app_settings, "EMAIL_SMTP_PASSWORD", None))
        )
        provider = SMTPEmailProvider(
            host=kwargs["host"] if "host" in kwargs else getattr(app_settings, "EMAIL_SMTP_HOST", None),
            port=kwargs["port"] if "port" in kwargs else getattr(app_settings, "EMAIL_SMTP_PORT", 587),
            from_email=kwargs["from_email"] if "from_email" in kwargs else getattr(app_settings, "EMAIL_FROM", None),
            username=kwargs["username"] if "username" in kwargs else getattr(app_settings, "EMAIL_SMTP_USERNAME", None),
            password=smtp_password,
            use_tls=kwargs["use_tls"] if "use_tls" in kwargs else getattr(app_settings, "EMAIL_SMTP_USE_TLS", True),
            use_ssl=kwargs["use_ssl"] if "use_ssl" in kwargs else getattr(app_settings, "EMAIL_SMTP_USE_SSL", False),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else getattr(app_settings, "EMAIL_TIMEOUT_SECONDS", 15.0)
            ),
        )

    if not kwargs and settings is None and not force_reload:
        _EMAIL_PROVIDER_CACHE[cache_key] = provider

    return provider


def clear_email_provider_cache() -> None:
    """Clears cached email provider instances (intended for test isolation)."""
    _EMAIL_PROVIDER_CACHE.clear()
