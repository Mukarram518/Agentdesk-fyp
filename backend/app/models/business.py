"""Business domain model representing tenant entities."""

from datetime import datetime
import re
from typing import Any, Dict, List, Optional, TYPE_CHECKING
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones
from sqlalchemy import String, Boolean, DateTime, Integer, Text, CheckConstraint, func, text
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.models import Base
from app.models.notification import (
    DEFAULT_NOTIFICATION_EVENT_PREFS_SERVER_DEFAULT_SQL,
    default_notification_event_preferences,
)

if TYPE_CHECKING:
    from app.models.business_member import BusinessMember
    from app.models.knowledge_file import KnowledgeFile
    from app.models.knowledge import KnowledgeBaseEntry
    from app.models.conversation import Conversation
    from app.models.agent_config import AgentConfig
    from app.models.lead import Lead
    from app.models.appointment import Appointment
    from app.models.whatsapp_integration import WhatsAppIntegration
    from app.models.analytics_snapshot import AnalyticsSnapshot


DEFAULT_BUSINESS_TIMEZONE: str = "Asia/Karachi"
DEFAULT_APPOINTMENT_DURATION_MINUTES: int = 30
WEEKDAY_KEYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
_HHMM_REGEX = re.compile(r"\A(?:[01]\d|2[0-3]):[0-5]\d\Z")


def default_operating_hours() -> Dict[str, Dict[str, Any]]:
    """Returns a fresh weekday operating_hours map with all seven days closed."""
    return {
        day: {"is_open": False, "intervals": []}
        for day in WEEKDAY_KEYS
    }


DEFAULT_OPERATING_HOURS_SERVER_DEFAULT_SQL: str = (
    "jsonb_build_object("
    + ", ".join(
        f"'{day}', jsonb_build_object('is_open', false, 'intervals', '[]'::jsonb)"
        for day in WEEKDAY_KEYS
    )
    + ")"
)


def validate_business_timezone(value: str) -> str:
    """Validates and normalizes a canonical IANA timezone identifier via zoneinfo."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Business timezone must be a non-empty IANA timezone name.")
    cleaned = value.strip()
    if len(cleaned) > 64:
        raise ValueError("Business timezone must not exceed 64 characters.")

    if cleaned not in available_timezones():
        raise ValueError(f"Unsupported IANA timezone '{cleaned}'.")
    try:
        ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise ValueError(f"Unsupported IANA timezone '{cleaned}'.") from exc
    return cleaned


def validate_operating_hours(value: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Validates structured weekday operating_hours JSONB mapping."""
    if not isinstance(value, dict):
        raise ValueError("operating_hours must be a dictionary keyed by weekday name.")
    expected = set(WEEKDAY_KEYS)
    if set(value.keys()) != expected:
        raise ValueError(
            "operating_hours must contain exactly the seven weekday keys: "
            + ", ".join(WEEKDAY_KEYS)
        )

    normalized: Dict[str, Dict[str, Any]] = {}
    for day in WEEKDAY_KEYS:
        schedule = value[day]
        if not isinstance(schedule, dict):
            raise ValueError(f"operating_hours['{day}'] must be an object.")
        extra_keys = set(schedule.keys()) - {"is_open", "intervals"}
        if extra_keys:
            raise ValueError(f"Unexpected keys in operating_hours['{day}']: {sorted(extra_keys)}")
        is_open = schedule.get("is_open")
        if not isinstance(is_open, bool):
            raise ValueError(f"operating_hours['{day}'].is_open must be a boolean.")
        intervals = schedule.get("intervals")
        if not isinstance(intervals, list):
            raise ValueError(f"operating_hours['{day}'].intervals must be a list.")
        if not is_open and intervals:
            raise ValueError(f"Closed day operating_hours['{day}'] cannot define open intervals.")
        if is_open and not intervals:
            raise ValueError(f"Open day operating_hours['{day}'] must define at least one interval.")

        clean_intervals: List[Dict[str, str]] = []
        for idx, item in enumerate(intervals):
            if not isinstance(item, dict):
                raise ValueError(f"operating_hours['{day}'].intervals[{idx}] must be an object.")
            if set(item.keys()) != {"open", "close"}:
                raise ValueError(
                    f"operating_hours['{day}'].intervals[{idx}] must contain only 'open' and 'close'."
                )
            open_time = item["open"]
            close_time = item["close"]
            if not isinstance(open_time, str) or not _HHMM_REGEX.fullmatch(open_time):
                raise ValueError(f"Invalid open time '{open_time}' on {day}; expected HH:MM.")
            if not isinstance(close_time, str) or not _HHMM_REGEX.fullmatch(close_time):
                raise ValueError(f"Invalid close time '{close_time}' on {day}; expected HH:MM.")
            if open_time >= close_time:
                raise ValueError(f"Interval open '{open_time}' must precede close '{close_time}' on {day}.")
            clean_intervals.append({"open": open_time, "close": close_time})

        clean_intervals.sort(key=lambda iv: iv["open"])
        for prev, curr in zip(clean_intervals, clean_intervals[1:]):
            if curr["open"] < prev["close"]:
                raise ValueError(f"Overlapping operating_hours intervals on {day}.")

        normalized[day] = {"is_open": is_open, "intervals": clean_intervals}
    return normalized


class Business(Base):
    """Business entity representing the primary tenant in AgentDesk.

    All tenant-scoped resources (conversations, leads, knowledge entries, etc.)
    belong to a Business via business_id foreign key relationships.
    """

    __tablename__ = "businesses"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    slug: Mapped[str] = mapped_column(
        String(100),
        unique=True,
        index=True,
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=func.true(),
        nullable=False,
    )
    allowed_origins: Mapped[List[str]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
    )
    public_widget_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
        unique=True,
        index=True,
        nullable=False,
    )
    widget_token_version: Mapped[int] = mapped_column(
        Integer,
        default=1,
        server_default=text("1"),
        nullable=False,
    )
    timezone: Mapped[str] = mapped_column(
        String(64),
        default=DEFAULT_BUSINESS_TIMEZONE,
        server_default=text(f"'{DEFAULT_BUSINESS_TIMEZONE}'"),
        nullable=False,
    )
    operating_hours: Mapped[Dict[str, Any]] = mapped_column(
        JSONB,
        default=default_operating_hours,
        server_default=text(DEFAULT_OPERATING_HOURS_SERVER_DEFAULT_SQL),
        nullable=False,
    )
    default_appointment_duration_minutes: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_APPOINTMENT_DURATION_MINUTES,
        server_default=text(str(DEFAULT_APPOINTMENT_DURATION_MINUTES)),
        nullable=False,
    )
    google_calendar_id: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    google_calendar_account_email: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    google_refresh_token: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    notification_email: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    notification_email_verified: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    notification_email_verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    notification_email_verification_token_hash: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    notification_email_verification_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    notification_in_app_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    notification_email_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    notification_sms_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    notification_sms_phone: Mapped[Optional[str]] = mapped_column(
        String(20),
        nullable=True,
        default=None,
    )
    notification_event_preferences: Mapped[Dict[str, bool]] = mapped_column(
        JSONB,
        default=default_notification_event_preferences,
        server_default=text(DEFAULT_NOTIFICATION_EVENT_PREFS_SERVER_DEFAULT_SQL),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    members: Mapped[List["BusinessMember"]] = relationship(
        "BusinessMember",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    knowledge_files: Mapped[List["KnowledgeFile"]] = relationship(
        "KnowledgeFile",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    knowledge_entries: Mapped[List["KnowledgeBaseEntry"]] = relationship(
        "KnowledgeBaseEntry",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    conversations: Mapped[List["Conversation"]] = relationship(
        "Conversation",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    agent_config: Mapped[Optional["AgentConfig"]] = relationship(
        "AgentConfig",
        back_populates="business",
        uselist=False,
        cascade="all, delete-orphan",
    )
    leads: Mapped[List["Lead"]] = relationship(
        "Lead",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    appointments: Mapped[List["Appointment"]] = relationship(
        "Appointment",
        back_populates="business",
        cascade="all, delete-orphan",
    )
    whatsapp_integration: Mapped[Optional["WhatsAppIntegration"]] = relationship(
        "WhatsAppIntegration",
        back_populates="business",
        uselist=False,
        cascade="all, delete-orphan",
    )
    analytics_snapshots: Mapped[List["AnalyticsSnapshot"]] = relationship(
        "AnalyticsSnapshot",
        back_populates="business",
        cascade="all, delete-orphan",
    )

    @validates("timezone")
    def _validate_timezone(self, key: str, value: str) -> str:
        return validate_business_timezone(value)

    @validates("operating_hours")
    def _validate_operating_hours(self, key: str, value: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        return validate_operating_hours(value)

    @validates("default_appointment_duration_minutes")
    def _validate_default_duration(self, key: str, value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("default_appointment_duration_minutes must be a positive integer.")
        return value

    @property
    def allowed_website_origins(self) -> List[str]:
        """Alias property for allowed_origins."""
        return self.allowed_origins if self.allowed_origins is not None else []

    @allowed_website_origins.setter
    def allowed_website_origins(self, value: List[str]) -> None:
        self.allowed_origins = value

    def is_origin_allowed(self, origin: Optional[str]) -> bool:
        """Determines if a candidate website origin is explicitly permitted.

        Security guarantees:
        - Rejects empty, whitespace, or None origins.
        - Rejects arbitrary origins by default (empty allowed_origins matches nothing).
        - RFC 6454-compliant origin normalization and exact equality comparison.
        - Prevents wildcard origins and unsafe substring/suffix matching.
        """
        from app.core.widget_auth import validate_business_origin

        return validate_business_origin(origin, self.allowed_origins)

    __table_args__ = (
        CheckConstraint(
            "widget_token_version >= 1",
            name="check_businesses_widget_token_version_positive",
        ),
        CheckConstraint(
            "char_length(btrim(timezone)) > 0",
            name="check_businesses_timezone_not_blank",
        ),
        CheckConstraint(
            "default_appointment_duration_minutes > 0",
            name="check_businesses_default_duration_positive",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<Business id={self.id} name={self.name} slug={self.slug} "
            f"is_active={self.is_active} public_widget_id={self.public_widget_id} "
            f"widget_token_version={self.widget_token_version} "
            f"allowed_origins={self.allowed_origins}>"
        )
