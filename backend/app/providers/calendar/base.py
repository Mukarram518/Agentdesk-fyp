"""Abstract CalendarProvider interface, typed schemas, and standardized exceptions (Phase 10 Step 3)."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
from typing import Any, Dict, List, Optional, Tuple
import uuid

from app.core.exceptions import AgentDeskException, ConfigurationError

# Least-privilege Google Calendar API v3 OAuth scopes verified against official Google docs:
# - calendar.events: view and edit events on user's calendars
# - calendar.calendarlist.readonly: list calendars user is subscribed to
# - calendar.events.freebusy: query availability / freebusy intervals
GOOGLE_CALENDAR_API_SCOPES: Tuple[str, ...] = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.events.freebusy",
)

# Combined OAuth scopes including minimal identity email scope to record connected account email
GOOGLE_CALENDAR_OAUTH_SCOPES: Tuple[str, ...] = (
    *GOOGLE_CALENDAR_API_SCOPES,
    "openid",
    "email",
)


def sanitize_calendar_error_message(message: str) -> str:
    """Redact credentials, OAuth tokens, and secrets from calendar error messages."""
    if not message:
        return ""
    sanitized = re.sub(
        r"(Bearer\s+)[A-Za-z0-9._~+/=-]+",
        r"\1[REDACTED]",
        message,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(
        r"(refresh_token|access_token|client_secret|encryption_key|token|secret)(\s*[:=]\s*)[^\s,;\"']+",
        r"\1\2[REDACTED]",
        sanitized,
        flags=re.IGNORECASE,
    )
    sanitized = re.sub(r"1//[A-Za-z0-9_-]{8,}", "[REDACTED_TOKEN]", sanitized)
    sanitized = re.sub(r"ya29\.[A-Za-z0-9._-]+", "[REDACTED_TOKEN]", sanitized)
    sanitized = re.sub(r"v1:[A-Za-z0-9_-]{20,}={0,2}", "[REDACTED_SECRET]", sanitized)
    return sanitized


def ensure_aware_datetime(value: datetime, *, field_name: str = "datetime") -> datetime:
    """Validate that a datetime value is timezone-aware (non-naive)."""
    if not isinstance(value, datetime):
        raise CalendarValidationError(f"{field_name} must be a datetime instance.")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise CalendarValidationError(f"{field_name} must be timezone-aware.")
    return value


def parse_rfc3339_datetime(raw_value: str, *, field_name: str = "timestamp") -> datetime:
    """Parse an RFC 3339 timestamp string into a timezone-aware datetime."""
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise CalendarResponseError(f"Calendar provider returned missing {field_name}.")
    normalized = raw_value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise CalendarResponseError(
            f"Calendar provider returned invalid {field_name} format."
        ) from exc
    if parsed.tzinfo is None or parsed.tzinfo.utcoffset(parsed) is None:
        raise CalendarResponseError(
            f"Calendar provider returned naive {field_name} without timezone offset."
        )
    return parsed


def _require_non_blank_str(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CalendarValidationError(f"{field_name} must be a non-empty string.")
    return value.strip()


class CalendarProviderError(AgentDeskException):
    """Base exception for all calendar provider failures with secret redaction."""

    def __init__(
        self,
        message: str = "Calendar provider error",
        *,
        provider_name: Optional[str] = None,
        status_code: int = 502,
    ) -> None:
        clean_msg = sanitize_calendar_error_message(message)
        super().__init__(clean_msg, status_code=status_code)
        self.message = clean_msg
        self.provider_name = provider_name


class CalendarConfigurationError(ConfigurationError, CalendarProviderError, ValueError):
    """Raised when calendar provider selection or required configuration is invalid."""

    def __init__(
        self,
        message: str = "Calendar provider configuration is invalid",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        clean_msg = sanitize_calendar_error_message(message)
        ConfigurationError.__init__(self, clean_msg)
        self.message = clean_msg
        self.provider_name = provider_name


class CalendarValidationError(CalendarProviderError, ValueError):
    """Raised when caller inputs (datetimes, IDs, credentials shape) fail validation."""

    def __init__(
        self,
        message: str = "Invalid calendar request parameters",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=400)


class CalendarAuthenticationError(CalendarProviderError):
    """Raised when OAuth credentials are invalid, expired, or revoked."""

    def __init__(
        self,
        message: str = "Calendar authentication failed or credentials were revoked.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=401)


class CalendarPermissionError(CalendarProviderError):
    """Raised when the connected account lacks permission for the target calendar/operation."""

    def __init__(
        self,
        message: str = "Insufficient permissions for the requested calendar operation.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=403)


class CalendarConflictError(CalendarProviderError):
    """Raised when a calendar slot or event conflicts with an existing calendar resource."""

    def __init__(
        self,
        message: str = "Calendar time slot or event conflicts with existing calendar state.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=409)


class CalendarRateLimitError(CalendarProviderError):
    """Raised when the upstream calendar provider enforces a rate limit or quota."""

    def __init__(
        self,
        message: str = "Calendar provider rate limit exceeded. Please retry shortly.",
        *,
        provider_name: Optional[str] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=429)
        self.retry_after = retry_after


class CalendarUnavailableError(CalendarProviderError):
    """Raised when the calendar provider is unreachable, unavailable (5xx), or times out."""

    def __init__(
        self,
        message: str = "Calendar provider is currently unavailable.",
        *,
        provider_name: Optional[str] = None,
        status_code: int = 503,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=status_code)


class CalendarTimeoutError(CalendarUnavailableError):
    """Raised when a calendar provider request exceeds its configured timeout."""

    def __init__(
        self,
        message: str = "Calendar provider request timed out.",
        *,
        provider_name: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=504)
        self.timeout_seconds = timeout_seconds


class CalendarResponseError(CalendarProviderError):
    """Raised when the calendar provider returns malformed, unexpected, or missing data."""

    def __init__(
        self,
        message: str = "Invalid response received from calendar provider.",
        *,
        provider_name: Optional[str] = None,
    ) -> None:
        super().__init__(message, provider_name=provider_name, status_code=502)


@dataclass(frozen=True, repr=False)
class CalendarCredentials:
    """Tenant-scoped encrypted calendar credentials passed from service layer to provider."""

    business_id: uuid.UUID
    encrypted_refresh_token: str = field(repr=False)
    calendar_id: str = "primary"
    account_email: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise CalendarValidationError("business_id must be a UUID.")
        object.__setattr__(
            self,
            "encrypted_refresh_token",
            _require_non_blank_str(
                self.encrypted_refresh_token,
                field_name="encrypted_refresh_token",
            ),
        )
        object.__setattr__(
            self,
            "calendar_id",
            _require_non_blank_str(self.calendar_id, field_name="calendar_id"),
        )

    def __repr__(self) -> str:
        return (
            f"CalendarCredentials(business_id={self.business_id!r}, "
            f"calendar_id={self.calendar_id!r}, "
            f"account_email={self.account_email!r}, "
            f"has_refresh_token=True)"
        )


@dataclass(frozen=True)
class CalendarInfo:
    """Normalized metadata describing an accessible external calendar."""

    id: str
    summary: str
    primary: bool = False
    time_zone: Optional[str] = None
    access_role: Optional[str] = None


@dataclass(frozen=True)
class CalendarBusyInterval:
    """Timezone-aware busy time window returned by a calendar provider."""

    start_at: datetime
    end_at: datetime

    def __post_init__(self) -> None:
        ensure_aware_datetime(self.start_at, field_name="start_at")
        ensure_aware_datetime(self.end_at, field_name="end_at")
        if self.end_at <= self.start_at:
            raise CalendarValidationError("Busy interval end_at must follow start_at.")

    def overlaps(self, window_start: datetime, window_end: datetime) -> bool:
        """Return True if this busy interval intersects `[window_start, window_end)`."""
        s_utc = self.start_at.astimezone(timezone.utc)
        e_utc = self.end_at.astimezone(timezone.utc)
        w_start = ensure_aware_datetime(window_start, field_name="window_start").astimezone(timezone.utc)
        w_end = ensure_aware_datetime(window_end, field_name="window_end").astimezone(timezone.utc)
        return s_utc < w_end and e_utc > w_start


@dataclass(frozen=True)
class CalendarAvailabilityRequest:
    """Request to query free/busy intervals for a business's selected calendar."""

    business_id: uuid.UUID
    calendar_id: str
    start_at: datetime
    end_at: datetime
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise CalendarValidationError("business_id must be a UUID.")
        object.__setattr__(
            self,
            "calendar_id",
            _require_non_blank_str(self.calendar_id, field_name="calendar_id"),
        )
        object.__setattr__(
            self,
            "timezone",
            _require_non_blank_str(self.timezone, field_name="timezone"),
        )
        ensure_aware_datetime(self.start_at, field_name="start_at")
        ensure_aware_datetime(self.end_at, field_name="end_at")
        if self.end_at <= self.start_at:
            raise CalendarValidationError("Availability end_at must follow start_at.")


@dataclass(frozen=True)
class CalendarAvailabilityResult:
    """Normalized free/busy response from a CalendarProvider."""

    calendar_id: str
    busy_intervals: List[CalendarBusyInterval]
    provider: str


@dataclass(frozen=True)
class CalendarEventCreateRequest:
    """Request to create a calendar event corresponding to an appointment."""

    business_id: uuid.UUID
    calendar_id: str
    summary: str
    start_at: datetime
    end_at: datetime
    description: Optional[str] = None
    timezone: Optional[str] = None
    attendees: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise CalendarValidationError("business_id must be a UUID.")
        object.__setattr__(
            self,
            "calendar_id",
            _require_non_blank_str(self.calendar_id, field_name="calendar_id"),
        )
        object.__setattr__(
            self,
            "summary",
            _require_non_blank_str(self.summary, field_name="summary"),
        )
        ensure_aware_datetime(self.start_at, field_name="start_at")
        ensure_aware_datetime(self.end_at, field_name="end_at")
        if self.end_at <= self.start_at:
            raise CalendarValidationError("Event end_at must follow start_at.")


@dataclass(frozen=True)
class CalendarEventUpdateRequest:
    """Request to update/reschedule an existing calendar event."""

    business_id: uuid.UUID
    calendar_id: str
    event_id: str
    summary: Optional[str] = None
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    description: Optional[str] = None
    timezone: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise CalendarValidationError("business_id must be a UUID.")
        object.__setattr__(
            self,
            "calendar_id",
            _require_non_blank_str(self.calendar_id, field_name="calendar_id"),
        )
        object.__setattr__(
            self,
            "event_id",
            _require_non_blank_str(self.event_id, field_name="event_id"),
        )
        if self.summary is not None:
            object.__setattr__(
                self,
                "summary",
                _require_non_blank_str(self.summary, field_name="summary"),
            )
        if (self.start_at is None) != (self.end_at is None):
            raise CalendarValidationError(
                "Both start_at and end_at must be provided together when rescheduling an event."
            )
        if self.start_at is not None and self.end_at is not None:
            ensure_aware_datetime(self.start_at, field_name="start_at")
            ensure_aware_datetime(self.end_at, field_name="end_at")
            if self.end_at <= self.start_at:
                raise CalendarValidationError("Event end_at must follow start_at.")
        if self.summary is None and self.start_at is None and self.description is None:
            raise CalendarValidationError(
                "At least one field (summary, start_at/end_at, or description) must be provided for update."
            )


@dataclass(frozen=True)
class CalendarEventCancelRequest:
    """Request to cancel/delete an existing calendar event."""

    business_id: uuid.UUID
    calendar_id: str
    event_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.business_id, uuid.UUID):
            raise CalendarValidationError("business_id must be a UUID.")
        object.__setattr__(
            self,
            "calendar_id",
            _require_non_blank_str(self.calendar_id, field_name="calendar_id"),
        )
        object.__setattr__(
            self,
            "event_id",
            _require_non_blank_str(self.event_id, field_name="event_id"),
        )


@dataclass(frozen=True)
class CalendarEventResult:
    """Standardized response returned by calendar event write operations."""

    event_id: str
    calendar_id: str
    provider: str
    status: str
    summary: Optional[str] = None
    start_at: Optional[datetime] = None
    end_at: Optional[datetime] = None
    html_link: Optional[str] = None


def validate_tenant_match(credentials: CalendarCredentials, request_business_id: uuid.UUID) -> None:
    """Ensure credentials and operation request belong to the exact same business tenant."""
    if credentials.business_id != request_business_id:
        raise CalendarValidationError(
            "Calendar credentials business_id does not match request business_id."
        )


class CalendarProvider(ABC):
    """Abstract base class for AgentDesk external calendar provider adapters."""

    provider_name: str

    @abstractmethod
    async def list_calendars(
        self,
        credentials: CalendarCredentials,
    ) -> List[CalendarInfo]:
        """Return accessible calendars for the authenticated business account."""
        raise NotImplementedError

    @abstractmethod
    async def get_availability(
        self,
        credentials: CalendarCredentials,
        request: CalendarAvailabilityRequest,
    ) -> CalendarAvailabilityResult:
        """Query busy intervals on the specified calendar within the requested window."""
        raise NotImplementedError

    @abstractmethod
    async def create_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCreateRequest,
    ) -> CalendarEventResult:
        """Create an external calendar event and return its external identifier."""
        raise NotImplementedError

    @abstractmethod
    async def update_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventUpdateRequest,
    ) -> CalendarEventResult:
        """Update or reschedule an existing external calendar event."""
        raise NotImplementedError

    @abstractmethod
    async def cancel_event(
        self,
        credentials: CalendarCredentials,
        request: CalendarEventCancelRequest,
    ) -> CalendarEventResult:
        """Cancel or delete an external calendar event."""
        raise NotImplementedError
