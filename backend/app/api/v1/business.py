"""Business API routes for AgentDesk onboarding, listing, and tenant scoping."""

import uuid
from typing import List, Optional, Tuple
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.business import (
    get_current_business_membership,
    require_business_owner,
)
from app.core.database import get_db
from app.core.rate_limit import (
    enforce_business_create_rate_limit,
    enforce_business_mutation_rate_limit,
)
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.models.user import User
from app.schemas.business import (
    BusinessBookingSettingsResponse,
    BusinessBookingSettingsUpdate,
    BusinessCreate,
    BusinessNotificationEmailUpdate,
    BusinessNotificationEmailVerificationSendResponse,
    BusinessNotificationEmailVerifyRequest,
    BusinessNotificationSettingsResponse,
    BusinessResponse,
    BusinessUpdate,
    BusinessWidgetOriginsUpdate,
    BusinessWidgetRotateRequest,
    BusinessWidgetRotateResponse,
    BusinessWidgetSettingsResponse,
)
from app.services.business_service import business_service

router = APIRouter()


@router.post(
    "",
    response_model=BusinessResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new business",
)
async def create_business(
    payload: BusinessCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessResponse:
    """Creates a new business entity and assigns the authenticated user as owner.

    Security Guarantees:
    - user_id and owner identity are strictly derived from the authenticated session.
    - Client-supplied role or owner tampering is prevented.
    - Slug collision results in a 409 Conflict.
    - Business and owner membership are committed atomically.
    """
    await enforce_business_create_rate_limit(user.id)
    business, membership = await business_service.create_business_for_user(
        db=db,
        user=user,
        name=payload.name,
        slug=payload.slug,
    )
    return BusinessResponse.from_orm_business(business, role=membership.role)


@router.get(
    "",
    response_model=List[BusinessResponse],
    status_code=status.HTTP_200_OK,
    summary="List authenticated user's active businesses",
)
async def list_businesses(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> List[BusinessResponse]:
    """Retrieves all active businesses the authenticated user is a member of.

    Security Guarantees:
    - Strictly scoped to the authenticated user's memberships.
    - Never returns businesses belonging to other tenants.
    - Deactivated businesses are excluded.
    - Attaches the authenticated user's actual role for each business.
    """
    items = await business_service.get_user_businesses_with_roles(db, user_id=user.id)
    return [
        BusinessResponse.from_orm_business(biz, role=role)
        for biz, role in items
    ]


@router.get(
    "/current",
    response_model=BusinessResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current active business",
)
async def get_current_business(
    business_and_member: Tuple[Business, BusinessMember] = Depends(
        get_current_business_membership
    ),
) -> BusinessResponse:
    """Returns the authenticated user's primary/active business and role.

    Guarantees:
    - Resolves business deterministically using the existing dependency.
    - Returns 404 if no active business is associated with the authenticated account.
    """
    business, membership = business_and_member
    return BusinessResponse.from_orm_business(business, role=membership.role)


@router.patch(
    "/current",
    response_model=BusinessResponse,
    status_code=status.HTTP_200_OK,
    summary="Update current business settings (owner only)",
)
async def update_current_business(
    payload: BusinessUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessResponse:
    """Updates owner-configurable business fields including independent notification_email."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.update_current_business(
        db,
        business_id=business.id,
        owner_login_email=user.email,
        fields_set=set(payload.model_fields_set),
        name=payload.name,
        notification_email=payload.notification_email,
        timezone_name=payload.timezone,
        default_appointment_duration_minutes=payload.default_appointment_duration_minutes,
    )
    await db.commit()
    await db.refresh(updated)
    return BusinessResponse.from_orm_business(updated, role=membership.role)


@router.get(
    "/current/notification-settings",
    response_model=BusinessNotificationSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current business notification email settings (owner only)",
)
async def get_current_business_notification_settings(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessNotificationSettingsResponse:
    """Returns independent notification, login, and Google Calendar email metadata."""
    business, _ = business_and_member
    data = await business_service.get_notification_settings(
        db,
        business_id=business.id,
        owner_login_email=user.email,
    )
    return BusinessNotificationSettingsResponse(**data)


@router.patch(
    "/current/notification-settings",
    response_model=BusinessNotificationSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Update current business notification email (owner only)",
)
async def update_current_business_notification_settings(
    payload: BusinessNotificationEmailUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessNotificationSettingsResponse:
    """Configures or clears the business notification recipient email cleanly."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.update_notification_email(
        db,
        business_id=business.id,
        owner_login_email=user.email,
        notification_email=payload.notification_email,
    )
    await db.commit()
    await db.refresh(updated)
    data = business_service.build_notification_settings_payload(
        updated,
        owner_login_email=user.email,
    )
    return BusinessNotificationSettingsResponse(**data)


@router.post(
    "/current/notification-email/send-verification",
    response_model=BusinessNotificationEmailVerificationSendResponse,
    status_code=status.HTTP_200_OK,
    summary="Send verification email for alternative notification recipient (owner only)",
)
async def send_notification_email_verification(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessNotificationEmailVerificationSendResponse:
    """Generates and emails a verification link/code to the configured alternative notification email."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    recipient_email, expires_minutes = (
        await business_service.send_notification_email_verification(
            db,
            business_id=business.id,
        )
    )
    return BusinessNotificationEmailVerificationSendResponse(
        sent=True,
        recipient_email=recipient_email,
        expires_in_minutes=expires_minutes,
        message=f"Verification email sent to {recipient_email}.",
    )


@router.post(
    "/current/notification-email/verify",
    response_model=BusinessNotificationSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Confirm alternative notification email verification token (owner only)",
)
async def verify_notification_email(
    payload: BusinessNotificationEmailVerifyRequest,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessNotificationSettingsResponse:
    """Confirms the verification token and enables notification delivery to the alternative email."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.verify_notification_email(
        db,
        business_id=business.id,
        token=payload.token,
    )
    await db.commit()
    await db.refresh(updated)
    data = business_service.build_notification_settings_payload(
        updated,
        owner_login_email=user.email,
    )
    return BusinessNotificationSettingsResponse(**data)


@router.get(
    "/current/widget",
    response_model=BusinessWidgetSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current business public widget identity and allowed origins",
)
async def get_current_business_widget_settings(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessWidgetSettingsResponse:
    """Retrieves public widget identity, token version, and allowed origins for the owner's business."""
    business, _ = business_and_member
    loaded = await business_service.get_widget_settings(db, business_id=business.id)
    return BusinessWidgetSettingsResponse.from_orm_business(loaded)


@router.put(
    "/current/widget",
    response_model=BusinessWidgetSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Replace current business widget allowed origins (PUT)",
)
async def update_current_business_widget_origins_put(
    payload: BusinessWidgetOriginsUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessWidgetSettingsResponse:
    """Validates, normalizes, and updates allowed_origins for the authenticated owner's business."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.update_allowed_origins(
        db=db,
        business_id=business.id,
        allowed_origins=payload.allowed_origins,
    )
    return BusinessWidgetSettingsResponse.from_orm_business(updated)


@router.patch(
    "/current/widget",
    response_model=BusinessWidgetSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Update current business widget allowed origins (PATCH)",
)
async def update_current_business_widget_origins_patch(
    payload: BusinessWidgetOriginsUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessWidgetSettingsResponse:
    """Validates, normalizes, and updates allowed_origins for the authenticated owner's business."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.update_allowed_origins(
        db=db,
        business_id=business.id,
        allowed_origins=payload.allowed_origins,
    )
    return BusinessWidgetSettingsResponse.from_orm_business(updated)


@router.post(
    "/current/widget/rotate",
    response_model=BusinessWidgetRotateResponse,
    status_code=status.HTTP_200_OK,
    summary="Rotate public widget identifier and increment token version",
)
async def rotate_current_business_public_widget_id(
    payload: Optional[BusinessWidgetRotateRequest] = None,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessWidgetRotateResponse:
    """Rotates public_widget_id and increments widget_token_version transactionally."""
    _ = payload  # Validated via strict schema (rejects injected fields like business_id)
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    rotated = await business_service.rotate_public_widget_id(db, business_id=business.id)
    return BusinessWidgetRotateResponse.from_orm_business(rotated)


@router.get(
    "/current/booking-settings",
    response_model=BusinessBookingSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current business appointment booking configuration",
)
async def get_current_business_booking_settings(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessBookingSettingsResponse:
    """Retrieves timezone, structured weekday operating hours, and default appointment duration."""
    business, _ = business_and_member
    loaded = await business_service.get_booking_settings(db, business_id=business.id)
    return BusinessBookingSettingsResponse.from_orm_business(loaded)


@router.patch(
    "/current/booking-settings",
    response_model=BusinessBookingSettingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Update current business appointment booking configuration",
)
async def update_current_business_booking_settings(
    payload: BusinessBookingSettingsUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> BusinessBookingSettingsResponse:
    """Updates timezone, operating hours, and/or default duration for the owner's business."""
    business, membership = business_and_member
    await enforce_business_mutation_rate_limit(membership.user_id, business.id)
    updated = await business_service.update_booking_settings(
        db,
        business_id=business.id,
        timezone=payload.timezone,
        operating_hours=payload.operating_hours,
        default_appointment_duration_minutes=payload.default_appointment_duration_minutes,
    )
    return BusinessBookingSettingsResponse.from_orm_business(updated)


@router.get(
    "/{business_id}",
    response_model=BusinessResponse,
    status_code=status.HTTP_200_OK,
    summary="Get business details by ID",
)
async def get_business_by_id(
    business_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BusinessResponse:
    """Retrieves business details by UUID if the authenticated user is an active member.

    Security Guarantees:
    - Enforces tenant isolation: nonexistent, unauthorized, or inactive businesses return 404.
    - Cross-tenant data existence is never disclosed.
    - User identity and role are strictly derived from the verified database membership.
    """
    result = await business_service.get_current_user_business(
        db=db, user_id=user.id, business_id=business_id
    )
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business not found.",
        )
    business, membership = result
    return BusinessResponse.from_orm_business(business, role=membership.role)
