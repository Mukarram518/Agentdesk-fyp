"""STT provider factory driven strictly by application configuration (Phase 12 Stage 1)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from app.core.config import Settings, get_settings
from app.providers.stt.base import STTConfigurationError, STTProvider
from app.providers.stt.deepgram_provider import DeepgramSTTProvider
from app.providers.stt.mock_provider import MockSTTProvider

SUPPORTED_STT_PROVIDERS = ("mock", "deepgram")

_STT_PROVIDER_CACHE: Dict[str, STTProvider] = {}


def get_stt_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> STTProvider:
    """Initialize the configured STTProvider ('mock' or 'deepgram')."""
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "STT_PROVIDER", "mock")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise STTConfigurationError(
            f"Invalid STT_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_STT_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_STT_PROVIDERS:
        raise STTConfigurationError(
            f"Unsupported STT_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_STT_PROVIDERS)}.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _STT_PROVIDER_CACHE:
        return _STT_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in ("failure_mode", "failure_message")
            if k in kwargs
        }
        provider: STTProvider = MockSTTProvider(**mock_kwargs)
    else:
        provider = DeepgramSTTProvider(
            api_key=(
                kwargs["api_key"]
                if "api_key" in kwargs
                else getattr(app_settings, "DEEPGRAM_API_KEY", None)
            ),
            model=(
                kwargs["model"]
                if "model" in kwargs
                else getattr(app_settings, "DEEPGRAM_MODEL", "nova-2")
            ),
            base_url=(
                kwargs["base_url"]
                if "base_url" in kwargs
                else getattr(app_settings, "DEEPGRAM_BASE_URL", "https://api.deepgram.com")
            ),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else getattr(app_settings, "DEEPGRAM_TIMEOUT_SECONDS", 15.0)
            ),
            http_client=kwargs.get("http_client"),
            transport=kwargs.get("transport"),
            ws_connect=kwargs.get("ws_connect"),
        )

    if not kwargs and settings is None:
        _STT_PROVIDER_CACHE[cache_key] = provider

    return provider


def clear_stt_provider_cache() -> None:
    """Clear the cached STT provider singletons (primarily for tests)."""
    _STT_PROVIDER_CACHE.clear()
