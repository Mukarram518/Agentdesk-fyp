"""Business service coordinating business creation, tenant validation, and memberships."""

import re
import uuid
from typing import Any, Dict, List, Optional, Tuple
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.core.widget_auth import validate_allowed_origins
from app.models.business import (
    Business,
    validate_business_timezone,
    validate_operating_hours,
)
from app.models.business_member import BusinessMember, MemberRole
from app.models.user import User
from app.repositories.business_repository import business_repository, BusinessRepository
from app.repositories.business_member_repository import (
    business_member_repository,
    BusinessMemberRepository,
)


class BusinessService:
    """Service encapsulating business onboarding and tenant scoping business logic."""

    def __init__(
        self,
        business_repo: BusinessRepository = business_repository,
        business_member_repo: BusinessMemberRepository = business_member_repository,
    ) -> None:
        self.business_repo = business_repo
        self.business_member_repo = business_member_repo

    @staticmethod
    def slugify(text: str) -> str:
        """Converts a business name into a URL-friendly slug.

        Normalizes to lowercase, strips apostrophes, replaces non-alphanumeric characters
        with hyphens, and removes leading/trailing hyphens.
        """
        # Lowercase and remove apostrophes
        s = text.lower().replace("'", "").replace("’", "")
        # Replace non-alphanumeric sequences with a hyphen
        s = re.sub(r"[^a-z0-9]+", "-", s)
        # Strip leading and trailing hyphens
        s = s.strip("-")
        return s

    async def create_business_for_user(
        self,
        db: AsyncSession,
        user: User,
        name: str,
        slug: Optional[str] = None,
    ) -> Tuple[Business, BusinessMember]:
        """Creates a new business entity and assigns the authenticated user as owner.

        Guarantees:
        - Validates business name and generates a URL-safe slug.
        - Enforces slug uniqueness and provides clear conflict messaging.
        - Atomically writes Business and BusinessMember in one transaction.
        - Rolls back completely on failure so no orphaned business or membership exists.
        - Strictly binds ownership to authenticated user.id with hardcoded 'owner' role.
        """
        if not user or not user.id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required to create a business.",
            )

        # 1. Normalize and validate business name
        cleaned_name = name.strip() if name else ""
        if not cleaned_name:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Business name cannot be empty.",
            )
        if len(cleaned_name) < 2 or len(cleaned_name) > 255:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Business name must be between 2 and 255 characters.",
            )

        # 2. Generate and validate URL slug
        if slug and slug.strip():
            cleaned_slug = self.slugify(slug.strip())
        else:
            cleaned_slug = self.slugify(cleaned_name)

        if not cleaned_slug or len(cleaned_slug) < 2:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Business name must contain at least 2 alphanumeric characters to produce a valid slug.",
            )
        if len(cleaned_slug) > 100:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Business slug cannot exceed 100 characters.",
            )

        # 3. Check slug availability
        existing = await self.business_repo.get_by_slug(db, cleaned_slug)
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A business with the slug '{cleaned_slug}' already exists.",
            )

        # 4. Atomic creation: Business + BusinessMember (owner)
        try:
            business = await self.business_repo.create_business(
                db=db,
                name=cleaned_name,
                slug=cleaned_slug,
                is_active=True,
            )
            membership = await self.business_member_repo.create_member(
                db=db,
                business_id=business.id,
                user_id=user.id,
                role=MemberRole.OWNER.value,
            )
            # Flush both entities together to check database integrity constraints
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            logger.warning(
                f"Integrity conflict creating business '{cleaned_name}' with slug '{cleaned_slug}': {exc}"
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A business with the slug '{cleaned_slug}' already exists.",
            )
        except Exception as exc:
            await db.rollback()
            logger.error(f"Unexpected error creating business '{cleaned_name}': {exc}")
            raise

        return business, membership

    async def get_user_businesses(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
    ) -> List[Business]:
        """Returns all active businesses the user belongs to, ordered by most recent."""
        return await self.business_repo.get_businesses_for_user(
            db, user_id=user_id, only_active=True
        )

    async def get_user_businesses_with_roles(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
    ) -> List[Tuple[Business, Optional[str]]]:
        """Returns all active businesses for the user paired with their membership role."""
        businesses = await self.get_user_businesses(db, user_id=user_id)
        results: List[Tuple[Business, Optional[str]]] = []
        for biz in businesses:
            membership = await self.business_member_repo.get_membership(
                db, business_id=biz.id, user_id=user_id
            )
            role = membership.role if membership else None
            results.append((biz, role))
        return results

    async def get_current_user_business(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[Tuple[Business, BusinessMember]]:
        """Retrieves an active business and membership for the authenticated user.

        Security Guarantees:
        - If business_id is provided, verifies that user_id is an active member of that business.
          Never returns a business purely because its ID was supplied by a client.
        - If business_id is not provided, deterministically selects the user's primary/first active business.
        - Returns None if the user has no active businesses or is not a member of the requested business.
        """
        if business_id is not None:
            # Explicit business requested: verify tenant authorization via membership
            membership = await self.business_member_repo.get_membership_with_business(
                db, business_id=business_id, user_id=user_id
            )
            if (
                not membership
                or not membership.business
                or not membership.business.is_active
            ):
                return None
            return membership.business, membership

        # Deterministic primary business lookup: most recent active membership
        memberships = await self.business_member_repo.list_memberships_for_user(db, user_id)
        for m in memberships:
            full_m = await self.business_member_repo.get_membership_with_business(
                db, business_id=m.business_id, user_id=user_id
            )
            if full_m and full_m.business and full_m.business.is_active:
                return full_m.business, full_m

        return None

    async def get_widget_settings(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
    ) -> Business:
        """Retrieves active business widget identity and origin settings for an authorized business."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Valid business_id is required.",
            )

        business = await self.business_repo.get_by_id(
            db,
            business_id=business_id,
            only_active=True,
        )
        if business is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )
        return business

    async def update_allowed_origins(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        allowed_origins: List[str],
    ) -> Business:
        """Validates, normalizes, and persists allowed_origins for an authorized business."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Valid business_id is required.",
            )

        try:
            normalized_origins = validate_allowed_origins(allowed_origins)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        business = await self.business_repo.update_allowed_origins(
            db=db,
            business_id=business_id,
            allowed_origins=normalized_origins,
        )
        if business is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )

        logger.info(
            f"Updated allowed_origins for business_id={business.id} "
            f"(count={len(business.allowed_origins)})"
        )
        return business

    async def rotate_public_widget_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        max_attempts: int = 3,
    ) -> Business:
        """Transactionally rotates public_widget_id and increments widget_token_version."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Valid business_id is required.",
            )

        last_error: Optional[Exception] = None
        for _ in range(max_attempts):
            try:
                async with db.begin_nested():
                    business = await self.business_repo.rotate_public_widget_id(
                        db=db,
                        business_id=business_id,
                    )
                if business is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Business not found.",
                    )

                logger.info(
                    f"Rotated public_widget_id for business_id={business.id} "
                    f"to token_version={business.widget_token_version}"
                )
                return business
            except IntegrityError as exc:
                last_error = exc
                logger.warning(
                    f"Unique collision rotating public_widget_id for business_id={business_id}; retrying."
                )

        logger.error(
            f"Exhausted retries rotating public_widget_id for business_id={business_id}: {last_error}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to generate a unique public widget identifier. Please try again.",
        )

    async def get_booking_settings(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
    ) -> Business:
        """Retrieves active business booking configuration (timezone, operating hours, duration)."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Valid business_id is required.",
            )

        business = await self.business_repo.get_by_id(
            db,
            business_id=business_id,
            only_active=True,
        )
        if business is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )
        return business

    async def update_booking_settings(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        timezone: Optional[str] = None,
        operating_hours: Optional[Dict[str, Any]] = None,
        default_appointment_duration_minutes: Optional[int] = None,
    ) -> Business:
        """Validates and updates booking timezone, operating hours, and default duration for a business."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Valid business_id is required.",
            )

        if (
            timezone is None
            and operating_hours is None
            and default_appointment_duration_minutes is None
        ):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="At least one booking setting must be provided.",
            )

        try:
            clean_timezone = (
                validate_business_timezone(timezone) if timezone is not None else None
            )
            clean_hours = (
                validate_operating_hours(operating_hours) if operating_hours is not None else None
            )
            if default_appointment_duration_minutes is not None:
                if (
                    isinstance(default_appointment_duration_minutes, bool)
                    or not isinstance(default_appointment_duration_minutes, int)
                    or default_appointment_duration_minutes <= 0
                ):
                    raise ValueError(
                        "default_appointment_duration_minutes must be a positive integer."
                    )
            clean_duration = default_appointment_duration_minutes
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        updated = await self.business_repo.update_booking_settings(
            db,
            business_id=business_id,
            timezone=clean_timezone,
            operating_hours=clean_hours,
            default_appointment_duration_minutes=clean_duration,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )

        logger.info(
            f"Updated booking settings for business_id={updated.id} "
            f"timezone={updated.timezone} default_duration={updated.default_appointment_duration_minutes}"
        )
        return updated


business_service = BusinessService()
