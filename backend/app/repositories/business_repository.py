"""Business database repository."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import uuid
from typing import Any, Dict, List, Optional, Union
from pydantic import SecretStr
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import decrypt_secret, encrypt_secret
from app.models.business import Business
from app.models.business_member import BusinessMember

_UNSET: Any = object()


@dataclass(frozen=True, repr=False)
class BusinessCalendarIntegration:
    """Tenant-scoped view of a business's Google Calendar integration data."""

    business_id: uuid.UUID
    google_calendar_id: Optional[str]
    google_calendar_account_email: Optional[str]
    google_refresh_token: Optional[str] = field(default=None, repr=False)
    has_refresh_token: bool = False

    def __repr__(self) -> str:
        return (
            f"BusinessCalendarIntegration(business_id={self.business_id!r}, "
            f"google_calendar_id={self.google_calendar_id!r}, "
            f"google_calendar_account_email={self.google_calendar_account_email!r}, "
            f"has_refresh_token={self.has_refresh_token!r})"
        )


def _normalize_optional_calendar_field(
    value: Optional[str],
    *,
    field_name: str,
    max_length: int = 255,
    lowercase: bool = False,
) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned.lower() if lowercase else cleaned


class BusinessRepository:
    """Repository handling persistence operations for Business entities."""

    async def create_business(
        self,
        db: AsyncSession,
        name: str,
        slug: str,
        is_active: bool = True,
    ) -> Business:
        """Creates and flushes a new business record without committing."""
        business = Business(
            name=name.strip(),
            slug=slug.strip().lower(),
            is_active=is_active,
        )
        db.add(business)
        await db.flush()
        return business

    async def get_by_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        only_active: bool = False,
    ) -> Optional[Business]:
        """Fetches a business by its UUID primary key."""
        stmt = select(Business).where(Business.id == business_id)
        if only_active:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_membership(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> Optional[BusinessMember]:
        """Fetches the membership link between a business and user if present."""
        stmt = select(BusinessMember).where(
            BusinessMember.business_id == business_id,
            BusinessMember.user_id == user_id,
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_slug(
        self,
        db: AsyncSession,
        slug: str,
        only_active: bool = False,
    ) -> Optional[Business]:
        """Fetches a business by its unique slug."""
        normalized_slug = slug.strip().lower()
        stmt = select(Business).where(Business.slug == normalized_slug)
        if only_active:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_businesses_for_user(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        only_active: bool = True,
    ) -> List[Business]:
        """Retrieves all businesses that a user is a member of through BusinessMember."""
        stmt = (
            select(Business)
            .join(BusinessMember, Business.id == BusinessMember.business_id)
            .where(BusinessMember.user_id == user_id)
            .order_by(Business.created_at.desc())
        )
        if only_active:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712
        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def get_primary_business_for_user(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Retrieves the first/primary business for a user if one exists."""
        businesses = await self.get_businesses_for_user(db, user_id, only_active=only_active)
        return businesses[0] if businesses else None

    async def get_by_public_widget_id(
        self,
        db: AsyncSession,
        public_widget_id: uuid.UUID,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Fetches a business by its non-secret public widget identifier."""
        stmt = select(Business).where(Business.public_widget_id == public_widget_id)
        if only_active:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def update_allowed_origins(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        allowed_origins: List[str],
    ) -> Optional[Business]:
        """Updates a business's normalized allowed_origins list within the active transaction."""
        business = await self.get_by_id(db, business_id=business_id, only_active=True)
        if business is None:
            return None

        business.allowed_origins = list(allowed_origins)
        await db.flush()
        await db.refresh(business)
        return business

    async def rotate_public_widget_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        new_public_widget_id: Optional[uuid.UUID] = None,
    ) -> Optional[Business]:
        """Atomically rotates public_widget_id and increments widget_token_version."""
        new_id = new_public_widget_id or uuid.uuid4()
        stmt = (
            update(Business)
            .where(
                Business.id == business_id,
                Business.is_active == True,  # noqa: E712
            )
            .values(
                public_widget_id=new_id,
                widget_token_version=Business.widget_token_version + 1,
                updated_at=func.now(),
            )
            .returning(Business.id)
        )
        res = await db.execute(stmt)
        updated_id = res.scalar_one_or_none()
        if updated_id is None:
            return None

        await db.flush()
        refreshed_stmt = (
            select(Business)
            .where(Business.id == business_id)
            .execution_options(populate_existing=True)
        )
        refreshed = await db.execute(refreshed_stmt)
        return refreshed.scalar_one_or_none()

    async def update_booking_settings(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        timezone: Optional[str] = None,
        operating_hours: Optional[Dict[str, Any]] = None,
        default_appointment_duration_minutes: Optional[int] = None,
    ) -> Optional[Business]:
        """Updates booking timezone, operating_hours, and/or default duration within active transaction."""
        business = await self.get_by_id(db, business_id=business_id, only_active=True)
        if business is None:
            return None

        if timezone is not None:
            business.timezone = timezone
        if operating_hours is not None:
            business.operating_hours = operating_hours
        if default_appointment_duration_minutes is not None:
            business.default_appointment_duration_minutes = default_appointment_duration_minutes

        await db.flush()
        await db.refresh(business)
        return business

    async def save_google_calendar_integration(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        google_calendar_id: Optional[str] = None,
        google_calendar_account_email: Optional[str] = None,
        refresh_token: str,
        only_active: bool = True,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[Business]:
        """Encrypt and persist Google Calendar integration fields for a tenant business."""
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            raise ValueError("refresh_token must be a non-empty string.")

        clean_calendar_id = _normalize_optional_calendar_field(
            google_calendar_id,
            field_name="google_calendar_id",
        )
        clean_account_email = _normalize_optional_calendar_field(
            google_calendar_account_email,
            field_name="google_calendar_account_email",
            lowercase=True,
        )

        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        business.google_calendar_id = clean_calendar_id
        business.google_calendar_account_email = clean_account_email
        business.google_refresh_token = encrypt_secret(
            refresh_token,
            business_id=business_id,
            encryption_key=encryption_key,
        )

        await db.flush()
        await db.refresh(business)
        return business

    async def get_google_calendar_integration(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        only_active: bool = True,
        include_refresh_token: bool = True,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[BusinessCalendarIntegration]:
        """Retrieve Google Calendar integration fields for a business, decrypting refresh token if requested."""
        stmt = (
            select(Business)
            .where(Business.id == business_id)
            .execution_options(populate_existing=True)
        )
        if only_active:
            stmt = stmt.where(Business.is_active == True)  # noqa: E712
        result = await db.execute(stmt)
        business = result.scalar_one_or_none()
        if business is None:
            return None

        encrypted_token = business.google_refresh_token
        has_token = bool(encrypted_token)
        decrypted_token: Optional[str] = None
        if include_refresh_token and encrypted_token is not None:
            decrypted_token = decrypt_secret(
                encrypted_token,
                business_id=business_id,
                encryption_key=encryption_key,
            )

        return BusinessCalendarIntegration(
            business_id=business.id,
            google_calendar_id=business.google_calendar_id,
            google_calendar_account_email=business.google_calendar_account_email,
            google_refresh_token=decrypted_token,
            has_refresh_token=has_token,
        )

    async def update_google_calendar_integration(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        google_calendar_id: Any = _UNSET,
        google_calendar_account_email: Any = _UNSET,
        refresh_token: Any = _UNSET,
        only_active: bool = True,
        encryption_key: Optional[Union[str, SecretStr, bytes]] = None,
    ) -> Optional[Business]:
        """Partially update selected Google Calendar fields for a tenant business."""
        clean_calendar_id = (
            _normalize_optional_calendar_field(
                google_calendar_id,
                field_name="google_calendar_id",
            )
            if google_calendar_id is not _UNSET
            else _UNSET
        )
        clean_account_email = (
            _normalize_optional_calendar_field(
                google_calendar_account_email,
                field_name="google_calendar_account_email",
                lowercase=True,
            )
            if google_calendar_account_email is not _UNSET
            else _UNSET
        )
        encrypted_token: Any = _UNSET
        if refresh_token is not _UNSET:
            if refresh_token is None:
                encrypted_token = None
            elif not isinstance(refresh_token, str) or not refresh_token.strip():
                raise ValueError("refresh_token must be a non-empty string or None.")
            else:
                encrypted_token = encrypt_secret(
                    refresh_token,
                    business_id=business_id,
                    encryption_key=encryption_key,
                )

        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        if clean_calendar_id is not _UNSET:
            business.google_calendar_id = clean_calendar_id
        if clean_account_email is not _UNSET:
            business.google_calendar_account_email = clean_account_email
        if encrypted_token is not _UNSET:
            business.google_refresh_token = encrypted_token

        await db.flush()
        await db.refresh(business)
        return business

    async def clear_google_calendar_integration(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Clear Google Calendar integration fields for a business within active transaction."""
        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        business.google_calendar_id = None
        business.google_calendar_account_email = None
        business.google_refresh_token = None

        await db.flush()
        await db.refresh(business)
        return business

    async def update_notification_email(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        notification_email: Optional[str],
        verified: bool,
        verified_at: Optional[datetime],
        clear_verification_token: bool = True,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Updates notification_email and its verification status without touching login/calendar emails."""
        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        business.notification_email = notification_email
        business.notification_email_verified = bool(verified)
        business.notification_email_verified_at = verified_at
        if clear_verification_token:
            business.notification_email_verification_token_hash = None
            business.notification_email_verification_expires_at = None

        await db.flush()
        await db.refresh(business)
        return business

    async def set_notification_email_verification_token(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Stores hashed single-use verification token metadata for pending alternative email."""
        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        business.notification_email_verification_token_hash = token_hash
        business.notification_email_verification_expires_at = expires_at
        await db.flush()
        await db.refresh(business)
        return business

    async def mark_notification_email_verified(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        verified_at: Optional[datetime] = None,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Marks the business's configured notification_email verified and clears the token hash."""
        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        business.notification_email_verified = True
        business.notification_email_verified_at = verified_at or datetime.now(timezone.utc)
        business.notification_email_verification_token_hash = None
        business.notification_email_verification_expires_at = None
        await db.flush()
        await db.refresh(business)
        return business

    async def update_business_profile(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        name: Any = _UNSET,
        timezone_name: Any = _UNSET,
        default_appointment_duration_minutes: Any = _UNSET,
        only_active: bool = True,
    ) -> Optional[Business]:
        """Updates top-level mutable business profile fields within the active transaction."""
        business = await self.get_by_id(db, business_id=business_id, only_active=only_active)
        if business is None:
            return None

        if name is not _UNSET and name is not None:
            business.name = str(name).strip()
        if timezone_name is not _UNSET and timezone_name is not None:
            business.timezone = str(timezone_name).strip()
        if (
            default_appointment_duration_minutes is not _UNSET
            and default_appointment_duration_minutes is not None
        ):
            business.default_appointment_duration_minutes = int(default_appointment_duration_minutes)

        await db.flush()
        await db.refresh(business)
        return business


business_repository = BusinessRepository()
