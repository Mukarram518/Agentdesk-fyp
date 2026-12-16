"""User database repository."""

from datetime import datetime
import uuid
from typing import Optional
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.user import User


class UserRepository:
    """Repository handling persistence operations for User entities."""

    async def get_by_id(self, db: AsyncSession, user_id: uuid.UUID) -> Optional[User]:
        """Fetches a user by primary key ID."""
        result = await db.execute(select(User).where(User.id == user_id))
        return result.scalar_one_or_none()

    async def get_by_email(self, db: AsyncSession, email: str) -> Optional[User]:
        """Fetches a user by email address (case-insensitive normalized)."""
        normalized_email = email.strip().lower()
        result = await db.execute(
            select(User).where(User.email == normalized_email)
        )
        return result.scalar_one_or_none()

    async def get_by_google_sub(self, db: AsyncSession, google_sub: str) -> Optional[User]:
        """Fetches a user by Google OAuth provider subject ID."""
        result = await db.execute(
            select(User).where(User.google_sub == google_sub)
        )
        return result.scalar_one_or_none()

    async def create_user(
        self,
        db: AsyncSession,
        email: str,
        password_hash: Optional[str] = None,
        full_name: Optional[str] = None,
        is_verified: bool = False,
        google_sub: Optional[str] = None,
    ) -> User:
        """Creates and persists a new user entity."""
        normalized_email = email.strip().lower()
        user = User(
            email=normalized_email,
            password_hash=password_hash,
            full_name=full_name.strip() if full_name else None,
            is_verified=is_verified,
            google_sub=google_sub,
            is_active=True,
        )
        db.add(user)
        await db.flush()
        return user

    async def set_verification_challenge(
        self,
        db: AsyncSession,
        user: User,
        *,
        code_hash: str,
        expires_at: datetime,
        sent_at: datetime,
    ) -> None:
        """Stores a fresh hashed email verification code and resets failed attempts."""
        user.email_verification_code_hash = code_hash
        user.email_verification_expires_at = expires_at
        user.email_verification_attempts = 0
        user.email_verification_sent_at = sent_at
        await db.flush()

    async def record_failed_verification_attempt(
        self,
        db: AsyncSession,
        user: User,
        *,
        max_attempts: int,
    ) -> int:
        """Increments failed attempts and invalidates the active code when exhausted."""
        next_attempts = int(user.email_verification_attempts or 0) + 1
        user.email_verification_attempts = next_attempts
        if next_attempts >= max_attempts:
            user.email_verification_code_hash = None
            user.email_verification_expires_at = None
        await db.flush()
        return next_attempts

    async def mark_email_verified(self, db: AsyncSession, user: User) -> None:
        """Marks user email verified and clears any active verification challenge."""
        user.is_verified = True
        user.email_verification_code_hash = None
        user.email_verification_expires_at = None
        user.email_verification_attempts = 0
        await db.flush()

    async def update_password_hash(
        self,
        db: AsyncSession,
        user: User,
        *,
        password_hash: str,
    ) -> None:
        """Updates a user's stored password hash."""
        user.password_hash = password_hash
        await db.flush()


user_repository = UserRepository()
