"""Lead domain model representing captured prospective business customers."""

from datetime import datetime, timezone
import enum
from typing import List, Optional, TYPE_CHECKING
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base
from app.models.conversation import ConversationChannel

if TYPE_CHECKING:
    from app.models.business import Business
    from app.models.conversation import Conversation
    from app.models.lead_notification_outbox import LeadNotificationOutbox


class LeadScore(str, enum.Enum):
    """Approved deterministic lead classifications (lowercase)."""

    HOT = "hot"
    WARM = "warm"
    COLD = "cold"


class LeadStatus(str, enum.Enum):
    """Approved lead lifecycle statuses (lowercase, consistent across DB/API/UI)."""

    NEW = "new"
    CONTACTED = "contacted"
    QUALIFIED = "qualified"
    CONVERTED = "converted"
    LOST = "lost"


VALID_LEAD_SCORES = frozenset(item.value for item in LeadScore)
VALID_LEAD_STATUSES = frozenset(item.value for item in LeadStatus)
VALID_LEAD_SOURCE_CHANNELS = frozenset(item.value for item in ConversationChannel)


def _utc_now() -> datetime:
    """Returns timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Lead(Base):
    """Lead entity representing a qualified/captured customer opportunity for a business.

    Multi-tenancy and referential integrity guarantees:
    - Scoped strictly to one tenant Business via non-null `business_id` (`ON DELETE CASCADE`).
    - Nullable `conversation_id` enforces tenant match via composite foreign key
      `(conversation_id, business_id) -> conversations(id, business_id)` with
      `ON DELETE SET NULL (conversation_id)` so leads persist if a conversation is removed.
    - Partial unique index on `(business_id, conversation_id) WHERE conversation_id IS NOT NULL`
      prevents duplicate leads for the same conversation within a business.
    - Check constraints enforce lowercase `score` ('hot', 'warm', 'cold'),
      `status` ('new', 'contacted', 'qualified', 'converted', 'lost'), and `source_channel`.
    """

    __tablename__ = "leads"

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
            name="fk_leads_business_id_businesses",
        ),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
    )
    name: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    contact: Mapped[Optional[str]] = mapped_column(
        String(255),
        nullable=True,
    )
    need: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
    )
    score: Mapped[str] = mapped_column(
        String(20),
        default=LeadScore.WARM.value,
        server_default=text("'warm'"),
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(30),
        default=LeadStatus.NEW.value,
        server_default=text("'new'"),
        nullable=False,
    )
    buying_signals: Mapped[List[str]] = mapped_column(
        JSONB,
        default=list,
        server_default=text("'[]'::jsonb"),
        nullable=False,
    )
    source_channel: Mapped[str] = mapped_column(
        String(50),
        default=ConversationChannel.WEB.value,
        server_default=text("'web'"),
        nullable=False,
    )
    notified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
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

    # Relationships
    business: Mapped["Business"] = relationship(
        "Business",
        back_populates="leads",
        overlaps="leads",
    )
    conversation: Mapped[Optional["Conversation"]] = relationship(
        "Conversation",
        back_populates="leads",
        foreign_keys="[Lead.conversation_id, Lead.business_id]",
        overlaps="business,leads",
    )
    outbox_events: Mapped[List["LeadNotificationOutbox"]] = relationship(
        "LeadNotificationOutbox",
        back_populates="lead",
        foreign_keys="[LeadNotificationOutbox.lead_id, LeadNotificationOutbox.business_id]",
        cascade="all, delete-orphan",
        overlaps="business,leads",
    )

    __table_args__ = (
        UniqueConstraint("id", "business_id", name="uq_leads_id_business_id"),
        ForeignKeyConstraint(
            ["conversation_id", "business_id"],
            ["conversations.id", "conversations.business_id"],
            ondelete="SET NULL (conversation_id)",
            name="fk_leads_conversation_business",
        ),
        CheckConstraint(
            "score IN ('hot', 'warm', 'cold')",
            name="check_leads_score",
        ),
        CheckConstraint(
            "status IN ('new', 'contacted', 'qualified', 'converted', 'lost')",
            name="check_leads_status",
        ),
        CheckConstraint(
            "source_channel IN ('web', 'whatsapp', 'voice')",
            name="check_leads_source_channel",
        ),
        Index("ix_leads_business_created", "business_id", "created_at"),
        Index("ix_leads_business_status", "business_id", "status"),
        Index("ix_leads_business_score", "business_id", "score"),
        Index(
            "uq_leads_business_conversation_not_null",
            "business_id",
            "conversation_id",
            unique=True,
            postgresql_where=text("conversation_id IS NOT NULL"),
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<Lead id={self.id} business_id={self.business_id} "
            f"conversation_id={self.conversation_id} score={self.score} status={self.status}>"
        )
