"""WhatsApp/Messaging provider factory driven strictly by configuration (Phase 11 Stage 2)."""

from typing import Any, Dict, Optional

from app.core.config import Settings, get_settings
from app.providers.messaging.base import MessagingConfigurationError, MessagingProvider
from app.providers.messaging.mock_provider import MockWhatsAppProvider
from app.providers.messaging.whatsapp_provider import MetaWhatsAppProvider

SUPPORTED_WHATSAPP_PROVIDERS = ("mock", "meta")

_WHATSAPP_PROVIDER_CACHE: Dict[str, MessagingProvider] = {}


def get_messaging_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> MessagingProvider:
    """Initialize the configured WhatsApp MessagingProvider ('mock' or 'meta').

    Rules:
    - Defaults to `settings.WHATSAPP_PROVIDER` (`'mock'` by default).
    - When `provider_type is None` and `settings is None` in `ENVIRONMENT='testing'`,
      defaults safely to `'mock'`.
    - Rejects unsupported provider names with `MessagingConfigurationError`.
    """
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "WHATSAPP_PROVIDER", "mock")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise MessagingConfigurationError(
            f"Invalid WHATSAPP_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_WHATSAPP_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_WHATSAPP_PROVIDERS:
        raise MessagingConfigurationError(
            f"Unsupported WHATSAPP_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_WHATSAPP_PROVIDERS)}.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _WHATSAPP_PROVIDER_CACHE:
        return _WHATSAPP_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in ("failure_mode", "failure_message", "retry_after")
            if k in kwargs
        }
        provider: MessagingProvider = MockWhatsAppProvider(**mock_kwargs)
    else:
        provider = MetaWhatsAppProvider(
            api_version=(
                kwargs["api_version"]
                if "api_version" in kwargs
                else getattr(app_settings, "WHATSAPP_API_VERSION", "v27.0")
            ),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else getattr(app_settings, "WHATSAPP_TIMEOUT_SECONDS", 10.0)
            ),
            encryption_key=(
                kwargs["encryption_key"]
                if "encryption_key" in kwargs
                else getattr(app_settings, "ENCRYPTION_KEY", None)
            ),
            api_base_url=(
                kwargs["api_base_url"]
                if "api_base_url" in kwargs
                else "https://graph.facebook.com"
            ),
            http_client=kwargs.get("http_client"),
            transport=kwargs.get("transport"),
        )

    if not kwargs and settings is None:
        _WHATSAPP_PROVIDER_CACHE[cache_key] = provider

    return provider


get_whatsapp_provider = get_messaging_provider


def clear_whatsapp_provider_cache() -> None:
    """Clear the process-level WhatsApp provider cache (primarily for tests)."""
    _WHATSAPP_PROVIDER_CACHE.clear()


clear_messaging_provider_cache = clear_whatsapp_provider_cache
