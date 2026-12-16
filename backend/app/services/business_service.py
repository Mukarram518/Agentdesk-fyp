"""Business service coordinating business creation, tenant validation, and memberships."""

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
import uuid
from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import logger
from app.core.validators import (
    MAX_APPOINTMENT_DURATION_MINUTES,
    normalize_email_or_raise,
)
from app.core.widget_auth import validate_allowed_origins
from app.providers.email import (
    EmailMessage,
    EmailProvider,
    get_email_provider,
    render_notification_email_verification_email,
)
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
                    or default_appointment_duration_minutes > MAX_APPOINTMENT_DURATION_MINUTES
                ):
                    raise ValueError(
                        f"default_appointment_duration_minutes must be an integer between 1 and {MAX_APPOINTMENT_DURATION_MINUTES}."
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

    NOTIFICATION_EMAIL_VERIFICATION_TTL_MINUTES = 30

    @staticmethod
    def _hash_verification_token(raw_token: str) -> str:
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    @staticmethod
    def build_notification_settings_payload(
        business: Business,
        *,
        owner_login_email: Optional[str],
    ) -> Dict[str, Any]:
        """Constructs safe notification-settings state showing separation of concerns."""
        now = datetime.now(timezone.utc)
        suggested_login = (
            owner_login_email.strip().lower()
            if isinstance(owner_login_email, str) and owner_login_email.strip()
            else None
        )
        configured = getattr(business, "notification_email", None)
        is_verified = bool(getattr(business, "notification_email_verified", False))
        verified_at = getattr(business, "notification_email_verified_at", None)
        token_hash = getattr(business, "notification_email_verification_token_hash", None)
        expires_at = getattr(business, "notification_email_verification_expires_at", None)

        if configured:
            verification_required = not is_verified
            delivery_enabled = is_verified
            effective_recipient = configured if is_verified else None
            pending_verification = bool(
                verification_required
                and token_hash
                and expires_at is not None
                and expires_at > now
            )
        else:
            verification_required = False
            delivery_enabled = bool(suggested_login)
            effective_recipient = suggested_login
            pending_verification = False

        return {
            "business_id": business.id,
            "notification_email": configured,
            "notification_email_verified": is_verified,
            "notification_email_verified_at": verified_at,
            "suggested_login_email": suggested_login,
            "effective_recipient_email": effective_recipient,
            "delivery_enabled": delivery_enabled,
            "verification_required": verification_required,
            "pending_verification": pending_verification,
            "google_calendar_account_email": getattr(
                business, "google_calendar_account_email", None
            ),
            "updated_at": business.updated_at,
        }

    async def get_notification_settings(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        owner_login_email: Optional[str],
    ) -> Dict[str, Any]:
        """Retrieves notification email configuration and verification status for owner's business."""
        business = await self.get_widget_settings(db, business_id=business_id)
        return self.build_notification_settings_payload(
            business,
            owner_login_email=owner_login_email,
        )

    async def update_notification_email(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        owner_login_email: Optional[str],
        notification_email: Optional[str],
    ) -> Business:
        """Sets or clears the business notification email without affecting login or Google Calendar."""
        business = await self.get_widget_settings(db, business_id=business_id)
        normalized_login = (
            owner_login_email.strip().lower()
            if isinstance(owner_login_email, str) and owner_login_email.strip()
            else None
        )

        if notification_email is None or not str(notification_email).strip():
            updated = await self.business_repo.update_notification_email(
                db,
                business_id=business.id,
                notification_email=None,
                verified=False,
                verified_at=None,
                clear_verification_token=True,
            )
            if updated is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Business not found.",
                )
            return updated

        try:
            normalized_target = normalize_email_or_raise(
                notification_email, field_name="Notification email"
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(exc),
            ) from exc

        # If owner enters their already-authenticated login email, mark verified immediately
        if normalized_login and normalized_target == normalized_login:
            updated = await self.business_repo.update_notification_email(
                db,
                business_id=business.id,
                notification_email=normalized_target,
                verified=True,
                verified_at=datetime.now(timezone.utc),
                clear_verification_token=True,
            )
            if updated is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Business not found.",
                )
            return updated

        # Preserve verified status only if the exact verified alternative email is re-submitted
        if (
            business.notification_email == normalized_target
            and bool(business.notification_email_verified)
        ):
            return business

        updated = await self.business_repo.update_notification_email(
            db,
            business_id=business.id,
            notification_email=normalized_target,
            verified=False,
            verified_at=None,
            clear_verification_token=True,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )
        return updated

    async def update_current_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        owner_login_email: Optional[str],
        fields_set: set[str],
        name: Optional[str] = None,
        notification_email: Optional[str] = None,
        timezone_name: Optional[str] = None,
        default_appointment_duration_minutes: Optional[int] = None,
    ) -> Business:
        """Applies partial business profile & notification_email updates for PATCH /businesses/current."""
        if not fields_set:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="At least one business setting must be provided.",
            )

        updated: Optional[Business] = None
        if any(
            k in fields_set
            for k in ("name", "timezone", "default_appointment_duration_minutes")
        ):
            updated = await self.business_repo.update_business_profile(
                db,
                business_id=business_id,
                name=name if "name" in fields_set else None,
                timezone_name=timezone_name if "timezone" in fields_set else None,
                default_appointment_duration_minutes=(
                    default_appointment_duration_minutes
                    if "default_appointment_duration_minutes" in fields_set
                    else None
                ),
            )
            if updated is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Business not found.",
                )

        if "notification_email" in fields_set:
            updated = await self.update_notification_email(
                db,
                business_id=business_id,
                owner_login_email=owner_login_email,
                notification_email=notification_email,
            )

        if updated is None:
            updated = await self.get_widget_settings(db, business_id=business_id)
        return updated

    async def send_notification_email_verification(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        email_provider: Optional[EmailProvider] = None,
    ) -> Tuple[str, int]:
        """Generates a single-use verification token, commits its hash, and emails the alternative recipient."""
        business = await self.get_widget_settings(db, business_id=business_id)
        target_email = getattr(business, "notification_email", None)
        if not target_email:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Save an alternative notification email before requesting verification.",
            )
        if bool(getattr(business, "notification_email_verified", False)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This notification email is already verified.",
            )

        raw_token = secrets.token_urlsafe(24)
        token_hash = self._hash_verification_token(raw_token)
        expires_minutes = self.NOTIFICATION_EMAIL_VERIFICATION_TTL_MINUTES
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=expires_minutes)

        updated = await self.business_repo.set_notification_email_verification_token(
            db,
            business_id=business.id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )
        await db.commit()
        await db.refresh(updated)

        settings = get_settings()
        base_frontend = (settings.FRONTEND_URL or "http://localhost:3000").rstrip("/")
        verification_url = f"{base_frontend}/settings?{urlencode({'notification_verify_token': raw_token})}"
        subject, html_body, text_body = render_notification_email_verification_email(
            business_name=updated.name,
            verification_email=target_email,
            verification_url=verification_url,
            verification_code=raw_token,
            expires_minutes=expires_minutes,
        )

        provider = email_provider or get_email_provider()
        try:
            send_res = await provider.send(
                EmailMessage(
                    recipient=target_email,
                    subject=subject,
                    html_body=html_body,
                    text_body=text_body,
                    from_email=getattr(settings, "EMAIL_FROM", None),
                    metadata={
                        "business_id": str(updated.id),
                        "purpose": "notification_email_verification",
                    },
                )
            )
            if not send_res.success:
                raise RuntimeError(send_res.error or "Email send unsuccessful.")
        except Exception as exc:
            logger.warning(
                f"Failed to send notification email verification for business_id={updated.id}: "
                f"{type(exc).__name__}"
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Unable to send verification email right now. Please try again later.",
            ) from exc

        logger.info(
            f"Dispatched notification email verification for business_id={updated.id}"
        )
        return target_email, expires_minutes

    async def verify_notification_email(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        token: str,
    ) -> Business:
        """Verifies a pending alternative notification email with constant-time hash comparison."""
        business = await self.get_widget_settings(db, business_id=business_id)
        if not business.notification_email:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No alternative notification email is configured for this business.",
            )
        if bool(business.notification_email_verified):
            return business

        stored_hash = business.notification_email_verification_token_hash
        expires_at = business.notification_email_verification_expires_at
        if not stored_hash or expires_at is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No pending verification request was found. Please send a new verification email.",
            )

        if datetime.now(timezone.utc) > expires_at:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="This verification token has expired. Please request a new verification email.",
            )

        candidate_hash = self._hash_verification_token(token.strip())
        if not hmac.compare_digest(candidate_hash, stored_hash):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid verification code or link.",
            )

        verified = await self.business_repo.mark_notification_email_verified(
            db,
            business_id=business.id,
        )
        if verified is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Business not found.",
            )
        logger.info(f"Verified notification email for business_id={verified.id}")
        return verified


business_service = BusinessService()
