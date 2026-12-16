"""User session domain model for secure authentication."""

import uuid
from datetime import datetime, timezone
from typing import Optional, TYPE_CHECKING
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

if TYPE_CHECKING:
    from app.models.user import User


SESSION_SCOPE_FULL = "full"
SESSION_SCOPE_VERIFICATION = "verification"
VALID_SESSION_SCOPES = (SESSION_SCOPE_FULL, SESSION_SCOPE_VERIFICATION)


class UserSession(Base):
    """UserSession entity representing active server-side sessions.

    Security guarantees:
    - Only the SHA-256 hash of the cryptographically random session token is stored.
    - Raw session tokens are never stored in the database.
    - Expiration and manual revocation are strictly checked.
    """

    __tablename__ = "user_sessions"
    __table_args__ = (
        CheckConstraint(
            "session_scope IN ('full', 'verification')",
            name="ck_user_sessions_session_scope",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=func.gen_random_uuid(),
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64),
        unique=True,
        index=True,
        nullable=False,
    )
    ip_address: Mapped[Optional[str]] = mapped_column(
        String(45),
        nullable=True,
    )
    user_agent: Mapped[Optional[str]] = mapped_column(
        String(500),
        nullable=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )
    is_revoked: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=func.false(),
        nullable=False,
        index=True,
    )
    session_scope: Mapped[str] = mapped_column(
        String(32),
        default=SESSION_SCOPE_FULL,
        server_default=text("'full'"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    user: Mapped["User"] = relationship(
        "User",
        back_populates="sessions",
    )

    @property
    def is_expired(self) -> bool:
        """Returns True if the session has expired."""
        now = datetime.now(timezone.utc)
        exp = self.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return exp <= now

    @property
    def is_full_session(self) -> bool:
        """Returns True if this session grants normal workspace access."""
        return self.session_scope == SESSION_SCOPE_FULL

    @property
    def is_valid(self) -> bool:
        """Returns True if the session is currently active, valid, and not revoked."""
        return not self.is_revoked and not self.is_expired

    def __repr__(self) -> str:
        return f"<UserSession id={self.id} user_id={self.user_id} is_revoked={self.is_revoked}>"
