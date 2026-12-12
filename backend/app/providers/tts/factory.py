"""TTS provider factory driven strictly by application configuration (Phase 12 Stage 1)."""

from __future__ import annotations

from typing import Any, Dict, Optional

from app.core.config import Settings, get_settings
from app.providers.tts.base import TTSConfigurationError, TTSProvider
from app.providers.tts.elevenlabs_provider import ElevenLabsTTSProvider
from app.providers.tts.mock_provider import MockTTSProvider

SUPPORTED_TTS_PROVIDERS = ("mock", "elevenlabs")

_TTS_PROVIDER_CACHE: Dict[str, TTSProvider] = {}


def get_tts_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> TTSProvider:
    """Initialize the configured TTSProvider ('mock' or 'elevenlabs')."""
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "TTS_PROVIDER", "mock")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise TTSConfigurationError(
            f"Invalid TTS_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_TTS_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_TTS_PROVIDERS:
        raise TTSConfigurationError(
            f"Unsupported TTS_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_TTS_PROVIDERS)}.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _TTS_PROVIDER_CACHE:
        return _TTS_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in ("default_voice_id", "failure_mode", "failure_message")
            if k in kwargs
        }
        provider: TTSProvider = MockTTSProvider(**mock_kwargs)
    else:
        provider = ElevenLabsTTSProvider(
            api_key=(
                kwargs["api_key"]
                if "api_key" in kwargs
                else getattr(app_settings, "ELEVENLABS_API_KEY", None)
            ),
            default_voice_id=(
                kwargs["default_voice_id"]
                if "default_voice_id" in kwargs
                else getattr(app_settings, "ELEVENLABS_DEFAULT_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
            ),
            model_id=(
                kwargs["model_id"]
                if "model_id" in kwargs
                else getattr(app_settings, "ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
            ),
            base_url=(
                kwargs["base_url"]
                if "base_url" in kwargs
                else getattr(app_settings, "ELEVENLABS_BASE_URL", "https://api.elevenlabs.io")
            ),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else getattr(app_settings, "ELEVENLABS_TIMEOUT_SECONDS", 15.0)
            ),
            http_client=kwargs.get("http_client"),
            transport=kwargs.get("transport"),
        )

    if not kwargs and settings is None:
        _TTS_PROVIDER_CACHE[cache_key] = provider

    return provider


def clear_tts_provider_cache() -> None:
    """Clear the cached TTS provider singletons (primarily for tests)."""
    _TTS_PROVIDER_CACHE.clear()
