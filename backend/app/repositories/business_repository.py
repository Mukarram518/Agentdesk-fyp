"""Business database repository."""

import uuid
from typing import Any, Dict, List, Optional
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business import Business
from app.models.business_member import BusinessMember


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


business_repository = BusinessRepository()
