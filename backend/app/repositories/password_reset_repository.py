"""Repository for single-use password reset token persistence."""

from datetime import datetime, timezone
from typing import Optional
import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.password_reset_token import PasswordResetToken


class PasswordResetRepository:
    """Database access layer for `password_reset_tokens`."""

    async def invalidate_active_tokens_for_user(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        *,
        revoked_at: Optional[datetime] = None,
    ) -> int:
        """Revokes all unused, non-revoked reset tokens belonging to `user_id`."""
        ts = revoked_at or datetime.now(timezone.utc)
        stmt = (
            update(PasswordResetToken)
            .where(
                PasswordResetToken.user_id == user_id,
                PasswordResetToken.used_at.is_(None),
                PasswordResetToken.revoked_at.is_(None),
            )
            .values(revoked_at=ts)
        )
        result = await db.execute(stmt)
        await db.flush()
        return int(result.rowcount or 0)

    async def create_reset_token(
        self,
        db: AsyncSession,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        requested_ip: Optional[str] = None,
    ) -> PasswordResetToken:
        """Creates and flushes a new password reset token record."""
        token = PasswordResetToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
            requested_ip=requested_ip[:45] if requested_ip else None,
        )
        db.add(token)
        await db.flush()
        return token

    async def get_by_token_hash(
        self,
        db: AsyncSession,
        token_hash: str,
        *,
        for_update: bool = False,
    ) -> Optional[PasswordResetToken]:
        """Fetches a reset token record by its SHA-256 hash."""
        stmt = select(PasswordResetToken).where(
            PasswordResetToken.token_hash == token_hash
        )
        if for_update:
            stmt = stmt.with_for_update()
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def mark_used(
        self,
        db: AsyncSession,
        reset_token: PasswordResetToken,
        *,
        used_at: Optional[datetime] = None,
    ) -> None:
        """Marks a password reset token as consumed."""
        reset_token.used_at = used_at or datetime.now(timezone.utc)
        await db.flush()


password_reset_repository = PasswordResetRepository()
