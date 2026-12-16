"""Owner-only, tenant-scoped in-app notifications and preferences API routes (Phase 17 Stage 2)."""

from typing import Optional, Tuple
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_current_user
from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.rate_limit import enforce_notification_rate_limit
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.models.user import User
from app.schemas.notification import (
    NotificationListResponse,
    NotificationMarkAllReadResponse,
    NotificationPreferencesResponse,
    NotificationPreferencesUpdate,
    NotificationResponse,
    NotificationUnreadCountResponse,
)
from app.services.notification_service import notification_service

router = APIRouter()


@router.get(
    "",
    response_model=NotificationListResponse,
    status_code=status.HTTP_200_OK,
    summary="List tenant-scoped notifications for the owner's business",
)
async def list_notifications(
    unread_only: bool = Query(default=False),
    event_type: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> NotificationListResponse:
    """Returns paginated notifications and current unread count strictly scoped to the owner's business."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    return await notification_service.list_notifications(
        db,
        business_id=business.id,
        unread_only=unread_only,
        event_type=event_type,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/unread-count",
    response_model=NotificationUnreadCountResponse,
    status_code=status.HTTP_200_OK,
    summary="Get unread notification count for the owner's business",
)
async def get_unread_notification_count(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> NotificationUnreadCountResponse:
    """Returns unread in-app notification badge count for the owner's business."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    count = await notification_service.get_unread_count(db, business_id=business.id)
    return NotificationUnreadCountResponse(unread_count=count)


@router.get(
    "/preferences",
    response_model=NotificationPreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Get channel and event notification preferences",
)
async def get_notification_preferences(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationPreferencesResponse:
    """Returns non-secret channel, recipient readiness, and event notification preferences."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    return await notification_service.get_preferences(
        db,
        business_id=business.id,
        owner_login_email=user.email,
    )


@router.patch(
    "/preferences",
    response_model=NotificationPreferencesResponse,
    status_code=status.HTTP_200_OK,
    summary="Update channel and event notification preferences",
)
async def update_notification_preferences(
    payload: NotificationPreferencesUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> NotificationPreferencesResponse:
    """Updates In-App, Email, Optional SMS settings, and per-event toggles for the owner's business."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    return await notification_service.update_preferences(
        db,
        business_id=business.id,
        owner_login_email=user.email,
        payload=payload,
    )


@router.post(
    "/read-all",
    response_model=NotificationMarkAllReadResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark all business notifications as read",
)
async def mark_all_notifications_read(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> NotificationMarkAllReadResponse:
    """Marks all unread notifications for the owner's business as read."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    updated_count = await notification_service.mark_all_read(db, business_id=business.id)
    return NotificationMarkAllReadResponse(updated_count=updated_count, unread_count=0)


@router.post(
    "/{notification_id}/read",
    response_model=NotificationResponse,
    status_code=status.HTTP_200_OK,
    summary="Mark a single notification as read",
)
async def mark_notification_read(
    notification_id: uuid.UUID,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> NotificationResponse:
    """Marks a specific tenant-owned notification as read (returns 404 across tenants)."""
    business, membership = business_and_member
    await enforce_notification_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    return await notification_service.mark_notification_read(
        db,
        business_id=business.id,
        notification_id=notification_id,
    )
