"""WhatsApp Business Cloud API integration model scoped per business (Phase 11 Stage 1)."""

from datetime import datetime
from typing import Optional, TYPE_CHECKING
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.business import Business


class WhatsAppIntegration(Base):
    """Per-business WhatsApp Cloud API integration credentials and phone mapping.

    Security & multi-tenancy guarantees:
    - Strictly 1-to-1 with `businesses` via unique `business_id` FK (`ON DELETE CASCADE`).
    - Unique indexed `phone_number_id` enables server-side tenant resolution from
      verified Meta webhook metadata (`metadata.phone_number_id`).
    - `encrypted_access_token` stores AES-256-GCM ciphertext bound to `business_id`
      via tenant AAD (`encrypt_secret`), never plaintext tokens.
    - `__repr__` never exposes `encrypted_access_token`.
    """

    __tablename__ = "whatsapp_integrations"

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
            name="fk_whatsapp_integrations_business_id_businesses",
        ),
        nullable=False,
    )
    phone_number_id: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
    )
    waba_id: Mapped[Optional[str]] = mapped_column(
        String(64),
        nullable=True,
        default=None,
    )
    display_phone_number: Mapped[Optional[str]] = mapped_column(
        String(32),
        nullable=True,
        default=None,
    )
    encrypted_access_token: Mapped[Optional[str]] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=func.true(),
        nullable=False,
    )
    connected_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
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

    business: Mapped["Business"] = relationship(
        "Business",
        back_populates="whatsapp_integration",
    )

    __table_args__ = (
        UniqueConstraint("business_id", name="uq_whatsapp_integrations_business_id"),
        Index(
            "ix_whatsapp_integrations_phone_number_id",
            "phone_number_id",
            unique=True,
        ),
        CheckConstraint(
            "char_length(btrim(phone_number_id)) > 0",
            name="check_whatsapp_integrations_phone_number_id_not_blank",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<WhatsAppIntegration id={self.id} business_id={self.business_id} "
            f"phone_number_id={self.phone_number_id!r} is_enabled={self.is_enabled}>"
        )
