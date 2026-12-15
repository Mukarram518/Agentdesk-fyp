"""Authenticated, owner-restricted Analytics API routes (Phase 15)."""

from datetime import date
from typing import Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.core.rate_limit import enforce_analytics_rate_limit
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.analytics import (
    AnalyticsFilterParams,
    AnalyticsIntentFilterParams,
    AnalyticsIntentsResponse,
    AnalyticsSummaryResponse,
    AnalyticsTimeseriesResponse,
)
from app.services.analytics_service import (
    AnalyticsValidationError,
    analytics_service,
)

router = APIRouter()


def get_analytics_filters(
    date_from: Optional[date] = Query(
        default=None,
        description="Inclusive start calendar date in the business timezone (YYYY-MM-DD).",
    ),
    date_to: Optional[date] = Query(
        default=None,
        description="Inclusive end calendar date in the business timezone (YYYY-MM-DD).",
    ),
) -> AnalyticsFilterParams:
    """Validates analytics date-range query filters."""
    try:
        return AnalyticsFilterParams(date_from=date_from, date_to=date_to)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid analytics date range parameters.",
        ) from exc


def get_analytics_intent_filters(
    date_from: Optional[date] = Query(
        default=None,
        description="Inclusive start calendar date in the business timezone (YYYY-MM-DD).",
    ),
    date_to: Optional[date] = Query(
        default=None,
        description="Inclusive end calendar date in the business timezone (YYYY-MM-DD).",
    ),
    limit: int = Query(
        default=10,
        description="Maximum number of intent entries to return (1-20).",
    ),
) -> AnalyticsIntentFilterParams:
    """Validates analytics intent breakdown query filters."""
    try:
        return AnalyticsIntentFilterParams(
            date_from=date_from,
            date_to=date_to,
            limit=limit,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid analytics intent query parameters.",
        ) from exc


@router.get(
    "/summary",
    response_model=AnalyticsSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve tenant-scoped analytics summary totals and channel distribution",
)
async def get_analytics_summary(
    filters: AnalyticsFilterParams = Depends(get_analytics_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsSummaryResponse:
    """Returns calls, chats, leads, bookings, and channel distribution for the owner's business."""
    business, membership = business_and_member
    await enforce_analytics_rate_limit(membership.user_id, business.id)
    try:
        return await analytics_service.get_summary(db, business=business, filters=filters)
    except HTTPException:
        raise
    except (AnalyticsValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid analytics date range parameters.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed loading analytics summary business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to load analytics summary right now.",
        ) from exc


@router.get(
    "/timeseries",
    response_model=AnalyticsTimeseriesResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve tenant-scoped daily activity timeseries with zero-filled quiet days",
)
async def get_analytics_timeseries(
    filters: AnalyticsFilterParams = Depends(get_analytics_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsTimeseriesResponse:
    """Returns chronological daily counts grouped in the business timezone."""
    business, membership = business_and_member
    await enforce_analytics_rate_limit(membership.user_id, business.id)
    try:
        return await analytics_service.get_timeseries(db, business=business, filters=filters)
    except HTTPException:
        raise
    except (AnalyticsValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid analytics date range parameters.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed loading analytics timeseries business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to load analytics timeseries right now.",
        ) from exc


@router.get(
    "/intents",
    response_model=AnalyticsIntentsResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve top deterministic customer intents for the owner's business",
)
async def get_analytics_intents(
    filters: AnalyticsIntentFilterParams = Depends(get_analytics_intent_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AnalyticsIntentsResponse:
    """Returns top classified customer intents computed deterministically from stored turns."""
    business, membership = business_and_member
    await enforce_analytics_rate_limit(membership.user_id, business.id)
    try:
        return await analytics_service.get_intents(db, business=business, filters=filters)
    except HTTPException:
        raise
    except (AnalyticsValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid analytics intent query parameters.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed loading analytics intents business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to load top intents right now.",
        ) from exc
