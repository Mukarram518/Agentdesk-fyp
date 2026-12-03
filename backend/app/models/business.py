"""Business domain model representing tenant entities."""

import uuid
from datetime import datetime
from typing import List, Optional, TYPE_CHECKING
from sqlalchemy import String, Boolean, DateTime, Integer, CheckConstraint, func, text
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.business_member import BusinessMember
    from app.models.knowledge_file import KnowledgeFile
    from app.models.knowledge import KnowledgeBaseEntry
    from app.models.conversation import Conversation
    from app.models.agent_config import AgentConfig
    from app.models.lead import Lead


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
    )

    def __repr__(self) -> str:
        return (
            f"<Business id={self.id} name={self.name} slug={self.slug} "
            f"is_active={self.is_active} public_widget_id={self.public_widget_id} "
            f"widget_token_version={self.widget_token_version} "
            f"allowed_origins={self.allowed_origins}>"
        )
