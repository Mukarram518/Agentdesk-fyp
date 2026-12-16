"""In-app notifications and durable notification delivery outbox models (Phase 17 Stage 2)."""

from datetime import datetime, timezone
import enum
from typing import Dict, Optional
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class NotificationEventType(str, enum.Enum):
    """Canonical business-owner notification event categories."""

    HOT_LEAD = "hot_lead"
    BOOKING_CREATED = "booking_created"
    BOOKING_CANCELLED = "booking_cancelled"
    BOOKING_RESCHEDULED = "booking_rescheduled"
    INTEGRATION_DISCONNECTED = "integration_disconnected"
    KNOWLEDGE_FILE_FAILED = "knowledge_file_failed"


class NotificationSeverity(str, enum.Enum):
    """UI severity tags for owner notification badges."""

    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


class NotificationChannel(str, enum.Enum):
    """Asynchronous external notification delivery channels handled by generic outbox."""

    EMAIL = "email"
    SMS = "sms"


class NotificationDeliveryStatus(str, enum.Enum):
    """Lifecycle states of generic notification delivery outbox jobs."""

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PERMANENTLY_FAILED = "permanently_failed"


VALID_NOTIFICATION_EVENT_TYPES = frozenset(item.value for item in NotificationEventType)
VALID_NOTIFICATION_SEVERITIES = frozenset(item.value for item in NotificationSeverity)
VALID_NOTIFICATION_CHANNELS = frozenset(item.value for item in NotificationChannel)
VALID_NOTIFICATION_DELIVERY_STATUSES = frozenset(item.value for item in NotificationDeliveryStatus)


def default_notification_event_preferences() -> Dict[str, bool]:
    """Returns fresh default owner notification preferences with all 6 events enabled."""
    return {event_type.value: True for event_type in NotificationEventType}


DEFAULT_NOTIFICATION_EVENT_PREFS_SERVER_DEFAULT_SQL: str = (
    "jsonb_build_object("
    + ", ".join(f"'{event_type.value}', true" for event_type in NotificationEventType)
    + ")"
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Notification(Base):
    """Tenant-scoped in-app notification displayed in the owner notification bell & drawer."""

    __tablename__ = "notifications"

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
            name="fk_notifications_business_id_businesses",
        ),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    severity: Mapped[str] = mapped_column(
        String(16),
        default=NotificationSeverity.INFO.value,
        server_default=text("'info'"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
    )
    message: Mapped[str] = mapped_column(
        String(600),
        nullable=False,
    )
    link_url: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    resource_type: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    resource_id: Mapped[Optional[str]] = mapped_column(
        String(128),
        nullable=True,
        default=None,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
    )
    is_read: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    read_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=func.now(),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "business_id",
            "idempotency_key",
            name="uq_notifications_business_idempotency",
        ),
        CheckConstraint(
            "event_type IN ('hot_lead', 'booking_created', 'booking_cancelled', "
            "'booking_rescheduled', 'integration_disconnected', 'knowledge_file_failed')",
            name="check_notifications_valid_event_type",
        ),
        CheckConstraint(
            "severity IN ('info', 'success', 'warning', 'error')",
            name="check_notifications_valid_severity",
        ),
        Index("ix_notifications_business_created", "business_id", "created_at"),
        Index(
            "ix_notifications_business_unread",
            "business_id",
            "is_read",
            "created_at",
        ),
    )


class NotificationDeliveryOutbox(Base):
    """Durable transactional outbox for Email & SMS owner event notifications."""

    __tablename__ = "notification_delivery_outbox"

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
            name="fk_notif_delivery_outbox_business_id_businesses",
        ),
        nullable=False,
    )
    notification_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "notifications.id",
            ondelete="SET NULL",
            name="fk_notif_delivery_outbox_notification_id_notifications",
        ),
        nullable=True,
        default=None,
    )
    event_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
    )
    message: Mapped[str] = mapped_column(
        String(600),
        nullable=False,
    )
    link_url: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
        default=None,
    )
    resource_type: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    resource_id: Mapped[Optional[str]] = mapped_column(
        String(128),
        nullable=True,
        default=None,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(160),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default=NotificationDeliveryStatus.PENDING.value,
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
        default=None,
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    last_error: Mapped[Optional[str]] = mapped_column(
        String(240),
        nullable=True,
        default=None,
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
        onupdate=_utc_now,
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "business_id",
            "channel",
            "idempotency_key",
            name="uq_notif_delivery_business_channel_idem",
        ),
        CheckConstraint(
            "event_type IN ('hot_lead', 'booking_created', 'booking_cancelled', "
            "'booking_rescheduled', 'integration_disconnected', 'knowledge_file_failed')",
            name="check_notif_delivery_valid_event_type",
        ),
        CheckConstraint(
            "channel IN ('email', 'sms')",
            name="check_notif_delivery_valid_channel",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'permanently_failed')",
            name="check_notif_delivery_valid_status",
        ),
        CheckConstraint(
            "attempts >= 0",
            name="check_notif_delivery_non_negative_attempts",
        ),
        Index(
            "ix_notif_delivery_outbox_business_id",
            "business_id",
        ),
        Index(
            "ix_notif_delivery_outbox_status_next_attempt",
            "status",
            "next_attempt_at",
        ),
        Index(
            "ix_notif_delivery_outbox_status_locked_at",
            "status",
            "locked_at",
        ),
    )
