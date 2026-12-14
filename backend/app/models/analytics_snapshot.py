"""AnalyticsSnapshot domain model storing daily per-business activity aggregates (Phase 15)."""

from datetime import date, datetime, timezone
from typing import Any, Dict, Optional, TYPE_CHECKING
import uuid

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.business import Business


def _utc_now() -> datetime:
    """Returns a timezone-aware UTC timestamp for SQLAlchemy defaults."""
    return datetime.now(timezone.utc)


class AnalyticsSnapshot(Base):
    """Daily aggregated activity snapshot strictly scoped to a single business tenant.

    Uniqueness & multi-tenancy guarantees:
    - Scoped to one tenant via non-null `business_id` (`ON DELETE CASCADE`).
    - `UNIQUE (business_id, date)` prevents duplicate daily snapshots per business.
    - Non-negative check constraints protect all aggregated counters.
    """

    __tablename__ = "analytics_snapshots"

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
            name="fk_analytics_snapshots_business_id_businesses",
        ),
        nullable=False,
    )
    date: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )
    calls: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    chats: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    leads: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    bookings: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    top_intents: Mapped[Optional[Dict[str, Any]]] = mapped_column(
        JSONB,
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

    business: Mapped["Business"] = relationship(
        "Business",
        back_populates="analytics_snapshots",
    )

    __table_args__ = (
        UniqueConstraint(
            "business_id",
            "date",
            name="uq_analytics_snapshots_business_date",
        ),
        CheckConstraint(
            "calls >= 0 AND chats >= 0 AND leads >= 0 AND bookings >= 0",
            name="check_analytics_snapshots_non_negative",
        ),
        Index(
            "ix_analytics_snapshots_business_date",
            "business_id",
            "date",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<AnalyticsSnapshot id={self.id} business_id={self.business_id} "
            f"date={self.date} calls={self.calls} chats={self.chats} "
            f"leads={self.leads} bookings={self.bookings}>"
        )
