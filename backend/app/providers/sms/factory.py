"""SMS provider factory driven strictly by backend configuration (Phase 17 Stage 2)."""

from typing import Any, Dict, Optional

from pydantic import SecretStr

from app.core.config import Settings, get_settings
from app.providers.sms.base import SMSConfigurationError, SMSProvider
from app.providers.sms.console_provider import ConsoleSMSProvider
from app.providers.sms.mock_provider import MockSMSProvider
from app.providers.sms.twilio_provider import TwilioSMSProvider

SUPPORTED_SMS_PROVIDERS = ("mock", "console", "twilio")
PRODUCTION_ALLOWED_SMS_PROVIDERS = ("twilio",)

_SMS_PROVIDER_CACHE: Dict[str, SMSProvider] = {}


def _extract_secret(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    return str(value)


def get_sms_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> SMSProvider:
    """Initializes the configured optional SMSProvider adapter ('mock', 'console', or 'twilio')."""
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "SMS_PROVIDER", "console")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise SMSConfigurationError(
            f"Invalid SMS_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_SMS_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_SMS_PROVIDERS:
        raise SMSConfigurationError(
            f"Unsupported SMS_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_SMS_PROVIDERS)}.",
            provider_name=selected,
        )

    if env_name == "production" and selected not in PRODUCTION_ALLOWED_SMS_PROVIDERS:
        raise SMSConfigurationError(
            f"SMS provider '{selected}' is forbidden in production. Configure Twilio to enable production SMS alerts.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _SMS_PROVIDER_CACHE:
        return _SMS_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in ("should_fail", "is_retryable_failure", "failure_message")
            if k in kwargs
        }
        provider: SMSProvider = MockSMSProvider(**mock_kwargs)
    elif selected == "console":
        provider = ConsoleSMSProvider()
    else:
        provider = TwilioSMSProvider(
            account_sid=(
                kwargs["account_sid"]
                if "account_sid" in kwargs
                else _extract_secret(getattr(app_settings, "TWILIO_ACCOUNT_SID", None))
            ),
            auth_token=(
                kwargs["auth_token"]
                if "auth_token" in kwargs
                else _extract_secret(getattr(app_settings, "TWILIO_AUTH_TOKEN", None))
            ),
            from_number=(
                kwargs["from_number"]
                if "from_number" in kwargs
                else getattr(app_settings, "TWILIO_FROM_NUMBER", None)
            ),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else float(getattr(app_settings, "SMS_TIMEOUT_SECONDS", 10.0))
            ),
            transport=kwargs.get("transport"),
        )

    if not kwargs and settings is None:
        _SMS_PROVIDER_CACHE[cache_key] = provider
    return provider


def clear_sms_provider_cache() -> None:
    """Clears cached SMSProvider instances (useful in tests)."""
    _SMS_PROVIDER_CACHE.clear()
