"""Authenticated, owner-restricted Global Search endpoint (Phase 17 Stage 3)."""

from typing import Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.core.rate_limit import enforce_global_search_rate_limit
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.search import GlobalSearchParams, GlobalSearchResponse
from app.services.search_service import search_service

router = APIRouter()


def get_global_search_params(
    q: Optional[str] = Query(
        default=None,
        description="Search term (1 to 120 characters).",
    ),
    limit: int = Query(
        default=5,
        description="Maximum results per section (1-20).",
    ),
) -> GlobalSearchParams:
    """Validates and bounds global search query and pagination limit."""
    try:
        return GlobalSearchParams(q=q or "", limit=limit)
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Please enter a valid search term (1 to 120 characters) and limit (1 to 20).",
        ) from exc


@router.get(
    "",
    response_model=GlobalSearchResponse,
    status_code=status.HTTP_200_OK,
    summary="Search across Conversations, Leads, Appointments, and Knowledge Base",
)
async def global_search(
    params: GlobalSearchParams = Depends(get_global_search_params),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> GlobalSearchResponse:
    """Returns grouped tenant-scoped search results strictly derived from owner membership."""
    business, membership = business_and_member
    await enforce_global_search_rate_limit(membership.user_id, business.id)

    try:
        return await search_service.global_search(
            db,
            business_id=business.id,
            query=params.q,
            limit=params.limit,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.warning(
            "Global search failed business_id=%s error_type=%s",
            business.id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to complete search right now. Please try again shortly.",
        ) from exc
