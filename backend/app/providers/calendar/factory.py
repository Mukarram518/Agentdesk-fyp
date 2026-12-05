"""Calendar provider factory driven strictly by backend configuration (Phase 10 Step 3)."""

from typing import Any, Dict, Optional

from app.core.config import Settings, get_settings
from app.providers.calendar.base import CalendarConfigurationError, CalendarProvider
from app.providers.calendar.google_provider import GoogleCalendarProvider
from app.providers.calendar.mock_provider import MockCalendarProvider

SUPPORTED_CALENDAR_PROVIDERS = ("mock", "google")

_CALENDAR_PROVIDER_CACHE: Dict[str, CalendarProvider] = {}


def get_calendar_provider(
    provider_type: Optional[str] = None,
    *,
    settings: Optional[Settings] = None,
    force_reload: bool = False,
    **kwargs: Any,
) -> CalendarProvider:
    """Initialize the configured CalendarProvider adapter ('mock' or 'google').

    Rules:
    - Defaults to `settings.CALENDAR_PROVIDER` (`'mock'` by default) so Phase 9 and
      disconnected businesses operate seamlessly without external dependencies.
    - When `provider_type is None` and `settings is None` in `ENVIRONMENT='testing'`,
      defaults safely to `'mock'`.
    - Rejects unsupported provider names with `CalendarConfigurationError`.
    """
    app_settings = settings or get_settings()
    env_name = str(getattr(app_settings, "ENVIRONMENT", "development") or "").strip().lower()

    if provider_type is not None:
        raw_type = provider_type
    elif settings is None and env_name == "testing":
        raw_type = "mock"
    else:
        raw_type = getattr(app_settings, "CALENDAR_PROVIDER", "mock")

    if not isinstance(raw_type, str) or not raw_type.strip():
        raise CalendarConfigurationError(
            f"Invalid CALENDAR_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_CALENDAR_PROVIDERS)}.",
            provider_name=str(raw_type),
        )

    selected = raw_type.strip().lower()
    if selected not in SUPPORTED_CALENDAR_PROVIDERS:
        raise CalendarConfigurationError(
            f"Unsupported CALENDAR_PROVIDER '{raw_type}'. Supported providers: {', '.join(SUPPORTED_CALENDAR_PROVIDERS)}.",
            provider_name=selected,
        )

    cache_key = f"{env_name}:{selected}"
    if not force_reload and not kwargs and settings is None and cache_key in _CALENDAR_PROVIDER_CACHE:
        return _CALENDAR_PROVIDER_CACHE[cache_key]

    if selected == "mock":
        mock_kwargs = {
            k: kwargs[k]
            for k in (
                "calendars",
                "busy_intervals",
                "detect_conflicts",
                "failure_mode",
                "failure_message",
            )
            if k in kwargs
        }
        provider: CalendarProvider = MockCalendarProvider(**mock_kwargs)
    else:
        provider = GoogleCalendarProvider(
            client_id=kwargs["client_id"] if "client_id" in kwargs else getattr(app_settings, "GOOGLE_CLIENT_ID", None),
            client_secret=(
                kwargs["client_secret"]
                if "client_secret" in kwargs
                else getattr(app_settings, "GOOGLE_CLIENT_SECRET", None)
            ),
            timeout_seconds=(
                kwargs["timeout_seconds"]
                if "timeout_seconds" in kwargs
                else getattr(app_settings, "GOOGLE_CALENDAR_TIMEOUT_SECONDS", 8.0)
            ),
            encryption_key=(
                kwargs["encryption_key"]
                if "encryption_key" in kwargs
                else getattr(app_settings, "ENCRYPTION_KEY", None)
            ),
            http_client=kwargs.get("http_client"),
            transport=kwargs.get("transport"),
        )

    if not kwargs and settings is None:
        _CALENDAR_PROVIDER_CACHE[cache_key] = provider

    return provider


def clear_calendar_provider_cache() -> None:
    """Clear the process-level calendar provider cache (primarily for tests)."""
    _CALENDAR_PROVIDER_CACHE.clear()
