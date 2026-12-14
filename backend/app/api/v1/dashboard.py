"""Authenticated, owner-restricted Dashboard Summary API route (Phase 14)."""

from typing import Tuple

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.dashboard import DashboardSummaryResponse
from app.services.dashboard_service import DashboardValidationError, dashboard_service

router = APIRouter()


@router.get(
    "/summary",
    response_model=DashboardSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve aggregated tenant-scoped summary for the owner dashboard",
)
async def get_dashboard_summary(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> DashboardSummaryResponse:
    """Returns real database-backed counts, recent items, and channel readiness for the owner's business."""
    business, _ = business_and_member
    try:
        return await dashboard_service.get_summary(db, business=business)
    except HTTPException:
        raise
    except DashboardValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid business workspace context.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed loading dashboard summary business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to load dashboard summary right now.",
        ) from exc
