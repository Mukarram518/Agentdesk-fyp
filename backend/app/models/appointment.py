"""Appointment domain model representing locally managed business bookings (Phase 9)."""

from datetime import datetime, timezone
import enum
from typing import Optional, TYPE_CHECKING
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ExcludeConstraint, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.models import Base

if TYPE_CHECKING:
    from app.models.business import Business
    from app.models.conversation import Conversation


DEFAULT_APPOINTMENT_DURATION_MINUTES: int = 30


class AppointmentStatus(str, enum.Enum):
    """Approved lowercase appointment lifecycle statuses (consistent across DB/API/UI)."""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    RESCHEDULED = "rescheduled"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


VALID_APPOINTMENT_STATUSES = frozenset(item.value for item in AppointmentStatus)
ACTIVE_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.PENDING.value,
        AppointmentStatus.CONFIRMED.value,
        AppointmentStatus.RESCHEDULED.value,
    }
)
NON_BLOCKING_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.CANCELLED.value,
        AppointmentStatus.COMPLETED.value,
    }
)
PERMITTED_APPOINTMENT_STATUS_TRANSITIONS = {
    AppointmentStatus.PENDING.value: frozenset(
        {
            AppointmentStatus.CONFIRMED.value,
            AppointmentStatus.CANCELLED.value,
        }
    ),
    AppointmentStatus.CONFIRMED.value: frozenset(
        {
            AppointmentStatus.RESCHEDULED.value,
            AppointmentStatus.CANCELLED.value,
            AppointmentStatus.COMPLETED.value,
        }
    ),
    AppointmentStatus.RESCHEDULED.value: frozenset(
        {
            AppointmentStatus.CANCELLED.value,
            AppointmentStatus.COMPLETED.value,
        }
    ),
    AppointmentStatus.CANCELLED.value: frozenset(),
    AppointmentStatus.COMPLETED.value: frozenset(),
}


def _utc_now() -> datetime:
    """Returns timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Appointment(Base):
    """Tenant-scoped appointment entity managed locally without requiring Google Calendar.

    Multi-tenancy & integrity guarantees:
    - Scoped strictly to one Business via `business_id` (`ON DELETE CASCADE`).
    - Nullable `conversation_id` enforces tenant match via composite foreign key
      `(conversation_id, business_id) -> conversations(id, business_id)` with
      `ON DELETE SET NULL (conversation_id)` so appointments survive conversation deletion.
    - Database-level PostgreSQL GiST exclusion constraint (`uq_appointments_no_active_overlap`)
      enforces at most one active booking at a time per business across
      `('pending', 'confirmed', 'rescheduled')` while excluding `('cancelled', 'completed')`.
    - Requires non-blank `customer_name` and at least one validated `customer_phone` or `customer_email`.
    - Nullable `google_event_id` remains reserved (`NULL`) until optional Phase 10 sync.
    """

    __tablename__ = "appointments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "businesses.id",
            ondelete="CASCADE",
            name="fk_appointments_business_id_businesses",
        ),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
    )
    customer_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    customer_phone: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
    )
    customer_email: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    duration_minutes: Mapped[int] = mapped_column(
        Integer,
        default=DEFAULT_APPOINTMENT_DURATION_MINUTES,
        server_default=text(str(DEFAULT_APPOINTMENT_DURATION_MINUTES)),
        nullable=False,
    )
    service: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    google_event_id: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(30),
        default=AppointmentStatus.CONFIRMED.value,
        server_default=text("'confirmed'"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    business: Mapped["Business"] = relationship(
        "Business",
        back_populates="appointments",
        overlaps="appointments",
    )
    conversation: Mapped[Optional["Conversation"]] = relationship(
        "Conversation",
        back_populates="appointments",
        foreign_keys="[Appointment.conversation_id, Appointment.business_id]",
        overlaps="business,appointments",
    )

    @validates("customer_name")
    def _validate_customer_name(self, key: str, value: str) -> str:
        from app.services.lead_scoring import _has_meaningful_text, _sanitize_preserving_unicode

        cleaned = _sanitize_preserving_unicode(
            value,
            field_name="customer_name",
            max_length=255,
        )
        if not cleaned or not _has_meaningful_text(cleaned, min_word_chars=2):
            raise ValueError("customer_name must contain a valid customer name.")
        return cleaned

    @validates("customer_phone")
    def _validate_customer_phone(self, key: str, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        from app.services.lead_scoring import _sanitize_preserving_unicode, validate_contact

        cleaned = _sanitize_preserving_unicode(
            value,
            field_name="customer_phone",
            max_length=64,
        )
        if cleaned is None:
            return None
        result = validate_contact(cleaned)
        if not result.is_valid or result.contact_type != "phone" or not result.normalized_contact:
            raise ValueError(result.reason or "customer_phone must be a valid phone number.")
        return result.normalized_contact

    @validates("customer_email")
    def _validate_customer_email(self, key: str, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        from app.services.lead_scoring import _sanitize_preserving_unicode, validate_contact

        cleaned = _sanitize_preserving_unicode(
            value,
            field_name="customer_email",
            max_length=255,
        )
        if cleaned is None:
            return None
        result = validate_contact(cleaned)
        if not result.is_valid or result.contact_type != "email" or not result.normalized_contact:
            raise ValueError(result.reason or "customer_email must be a valid email address.")
        return result.normalized_contact

    @validates("service")
    def _validate_service(self, key: str, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        from app.services.lead_scoring import _sanitize_preserving_unicode

        return _sanitize_preserving_unicode(value, field_name="service", max_length=255)

    @validates("scheduled_at")
    def _validate_scheduled_at(self, key: str, value: datetime) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("scheduled_at must be a timezone-aware datetime.")
        return value.astimezone(timezone.utc)

    @validates("duration_minutes")
    def _validate_duration_minutes(self, key: str, value: int) -> int:
        from app.core.validators import MAX_APPOINTMENT_DURATION_MINUTES

        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
            or value > MAX_APPOINTMENT_DURATION_MINUTES
        ):
            raise ValueError(
                f"duration_minutes must be an integer between 1 and {MAX_APPOINTMENT_DURATION_MINUTES}."
            )
        return value

    @validates("status")
    def _validate_status(self, key: str, value: str) -> str:
        if not isinstance(value, str) or value not in VALID_APPOINTMENT_STATUSES:
            raise ValueError(
                f"Invalid appointment status '{value}'. "
                f"Allowed values: {sorted(VALID_APPOINTMENT_STATUSES)}."
            )
        return value

    __table_args__ = (
        UniqueConstraint("id", "business_id", name="uq_appointments_id_business_id"),
        ForeignKeyConstraint(
            ["conversation_id", "business_id"],
            ["conversations.id", "conversations.business_id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_appointments_conversation_business",
        ),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'rescheduled', 'cancelled', 'completed')",
            name="check_appointments_status",
        ),
        CheckConstraint(
            "duration_minutes > 0",
            name="check_appointments_duration_positive",
        ),
        CheckConstraint(
            "char_length(btrim(customer_name)) > 0",
            name="check_appointments_customer_name_not_blank",
        ),
        CheckConstraint(
            "(customer_phone IS NOT NULL AND char_length(btrim(customer_phone)) > 0) "
            "OR (customer_email IS NOT NULL AND char_length(btrim(customer_email)) > 0)",
            name="check_appointments_customer_contact_present",
        ),
        ExcludeConstraint(
            (text("business_id"), "="),
            (
                text(
                    "tsrange((scheduled_at AT TIME ZONE 'UTC'), "
                    "(scheduled_at AT TIME ZONE 'UTC') + make_interval(mins => duration_minutes), '[)')"
                ),
                "&&",
            ),
            name="uq_appointments_no_active_overlap",
            using="gist",
            where=text("status IN ('pending', 'confirmed', 'rescheduled')"),
        ),
        Index("ix_appointments_business_scheduled", "business_id", "scheduled_at"),
        Index("ix_appointments_business_status", "business_id", "status"),
    )

    def __repr__(self) -> str:
        return (
            f"<Appointment id={self.id} business_id={self.business_id} "
            f"scheduled_at={self.scheduled_at} duration_minutes={self.duration_minutes} "
            f"status={self.status}>"
        )
