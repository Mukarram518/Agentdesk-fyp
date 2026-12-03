"""Transactional outbox model for reliable owner lead notifications (Phase 8.4 Hardening)."""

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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.lead import Lead


class OutboxEventType(str, enum.Enum):
    """Supported transactional outbox event types for leads."""

    LEAD_CREATED = "lead_created"


class OutboxStatus(str, enum.Enum):
    """Lifecycle states of a transactional notification outbox entry."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PERMANENTLY_FAILED = "permanently_failed"


VALID_OUTBOX_EVENT_TYPES = frozenset(item.value for item in OutboxEventType)
VALID_OUTBOX_STATUSES = frozenset(item.value for item in OutboxStatus)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LeadNotificationOutbox(Base):
    """Database-backed transactional outbox record for lead owner email alerts.

    Guarantees:
    - Committed atomically in the exact same PostgreSQL transaction as the parent `Lead`.
    - Composite foreign key `(lead_id, business_id) -> leads(id, business_id)` enforces
      cross-tenant integrity at the database level.
    - Unique constraint on `(lead_id, event_type)` prevents duplicate outbox entries.
    - Tracks bounded attempts, `next_attempt_at` exponential backoff, `locked_at` stale
      crash recovery, `processed_at`, and sanitized `last_error` (zero PII).
    """

    __tablename__ = "lead_notification_outbox"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        index=True,
    )
    business_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "businesses.id",
            ondelete="CASCADE",
            name="fk_outbox_business_id_businesses",
        ),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(64),
        default=OutboxEventType.LEAD_CREATED.value,
        server_default=text("'lead_created'"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default=OutboxStatus.PENDING.value,
        server_default=text("'pending'"),
        nullable=False,
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=func.now(),
        nullable=False,
    )
    locked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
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

    lead: Mapped["Lead"] = relationship(
        "Lead",
        back_populates="outbox_events",
        foreign_keys="[LeadNotificationOutbox.lead_id, LeadNotificationOutbox.business_id]",
        overlaps="outbox_events",
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["lead_id", "business_id"],
            ["leads.id", "leads.business_id"],
            ondelete="CASCADE",
            name="fk_outbox_lead_business",
        ),
        UniqueConstraint(
            "lead_id",
            "event_type",
            name="uq_outbox_lead_event_type",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'permanently_failed')",
            name="check_outbox_status",
        ),
        CheckConstraint(
            "event_type IN ('lead_created')",
            name="check_outbox_event_type",
        ),
        CheckConstraint(
            "attempts >= 0",
            name="check_outbox_attempts_non_negative",
        ),
        Index(
            "ix_outbox_status_next_attempt",
            "status",
            "next_attempt_at",
        ),
        Index(
            "ix_outbox_status_locked_at",
            "status",
            "locked_at",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<LeadNotificationOutbox id={self.id} lead_id={self.lead_id} "
            f"business_id={self.business_id} status={self.status} attempts={self.attempts}>"
        )
