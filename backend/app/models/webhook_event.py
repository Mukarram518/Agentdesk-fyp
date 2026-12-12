"""Durable webhook event deduplication model (Phase 11 Stage 1)."""

from datetime import datetime
import enum
from typing import Optional, TYPE_CHECKING
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.business import Business


class WebhookEventStatus(str, enum.Enum):
    """Lifecycle states for idempotent external webhook processing."""

    RECEIVED = "received"
    PROCESSED = "processed"
    IGNORED = "ignored"
    FAILED = "failed"


VALID_WEBHOOK_EVENT_STATUSES = frozenset(item.value for item in WebhookEventStatus)


class WebhookEvent(Base):
    """Idempotency ledger preventing duplicate processing of webhook deliveries.

    Guarantees:
    - Unique constraint on `(provider, external_event_id)` enforces atomic
      deduplication even across concurrent webhook retries.
    - `business_id` is nullable so unmapped or unrecognized external events
      can still be safely audited without failing foreign-key constraints.
    """

    __tablename__ = "webhook_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
    )
    external_event_id: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    business_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "businesses.id",
            ondelete="SET NULL",
            name="fk_webhook_events_business_id_businesses",
        ),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        default=WebhookEventStatus.RECEIVED.value,
        server_default=text("'received'"),
        nullable=False,
    )
    error_code: Mapped[Optional[str]] = mapped_column(
        String(100),
        nullable=True,
        default=None,
    )
    processed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    business: Mapped[Optional["Business"]] = relationship(
        "Business",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "provider",
            "external_event_id",
            name="uq_webhook_events_provider_external_event_id",
        ),
        CheckConstraint(
            "char_length(btrim(provider)) > 0",
            name="check_webhook_events_provider_not_blank",
        ),
        CheckConstraint(
            "char_length(btrim(external_event_id)) > 0",
            name="check_webhook_events_external_event_id_not_blank",
        ),
        CheckConstraint(
            "char_length(btrim(event_type)) > 0",
            name="check_webhook_events_event_type_not_blank",
        ),
        CheckConstraint(
            "status IN ('received', 'processed', 'ignored', 'failed')",
            name="check_webhook_events_status",
        ),
        Index("ix_webhook_events_business_id", "business_id"),
        Index("ix_webhook_events_status", "status"),
    )

    def __repr__(self) -> str:
        return (
            f"<WebhookEvent id={self.id} provider={self.provider!r} "
            f"external_event_id={self.external_event_id!r} "
            f"business_id={self.business_id} status={self.status!r}>"
        )
