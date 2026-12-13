"""Authenticated, owner-restricted Lead Inbox & CSV export API routes (Phase 8.5)."""

from datetime import datetime
from typing import Optional, Tuple
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.core.rate_limit import enforce_lead_export_rate_limit
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.lead import (
    LeadFilterParams,
    LeadListResponse,
    LeadResponse,
    LeadStatusUpdate,
)
from app.services.lead_service import (
    LeadNotFoundError,
    LeadValidationError,
    lead_service,
)

router = APIRouter()


def _build_filter_params(
    *,
    status_filter: Optional[str],
    score_filter: Optional[str],
    date_from: Optional[datetime],
    date_to: Optional[datetime],
    sort: str,
    order: str,
    limit: int = 50,
    offset: int = 0,
) -> LeadFilterParams:
    """Validates Lead query filters uniformly using LeadFilterParams."""
    try:
        return LeadFilterParams(
            status=status_filter,
            score=score_filter,
            date_from=date_from,
            date_to=date_to,
            sort=sort,
            order=order,
            limit=limit,
            offset=offset,
        )
    except (ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid lead query filter or sorting parameters.",
        ) from exc


def get_lead_list_filters(
    status_param: Optional[str] = Query(
        default=None,
        alias="status",
        description="Filter by lead status ('new', 'contacted', 'qualified', 'converted', 'lost').",
    ),
    score_param: Optional[str] = Query(
        default=None,
        alias="score",
        description="Filter by lead score ('hot', 'warm', 'cold').",
    ),
    date_from: Optional[datetime] = Query(
        default=None,
        description="Inclusive lower bound for lead creation timestamp (ISO-8601).",
    ),
    date_to: Optional[datetime] = Query(
        default=None,
        description="Inclusive upper bound for lead creation timestamp (ISO-8601).",
    ),
    sort: str = Query(
        default="created_at",
        description="Allowlisted sort field ('created_at', 'updated_at', 'score', 'status').",
    ),
    order: str = Query(
        default="desc",
        description="Sort direction ('asc' or 'desc').",
    ),
    limit: int = Query(
        default=50,
        ge=1,
        le=200,
        description="Maximum leads per page (1-200).",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Pagination offset (>= 0).",
    ),
) -> LeadFilterParams:
    """Parses and validates paginated Lead Inbox filter/sort parameters."""
    return _build_filter_params(
        status_filter=status_param,
        score_filter=score_param,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        order=order,
        limit=limit,
        offset=offset,
    )


def get_lead_export_filters(
    status_param: Optional[str] = Query(
        default=None,
        alias="status",
        description="Filter by lead status ('new', 'contacted', 'qualified', 'converted', 'lost').",
    ),
    score_param: Optional[str] = Query(
        default=None,
        alias="score",
        description="Filter by lead score ('hot', 'warm', 'cold').",
    ),
    date_from: Optional[datetime] = Query(
        default=None,
        description="Inclusive lower bound for lead creation timestamp (ISO-8601).",
    ),
    date_to: Optional[datetime] = Query(
        default=None,
        description="Inclusive upper bound for lead creation timestamp (ISO-8601).",
    ),
    sort: str = Query(
        default="created_at",
        description="Allowlisted sort field ('created_at', 'updated_at', 'score', 'status').",
    ),
    order: str = Query(
        default="desc",
        description="Sort direction ('asc' or 'desc').",
    ),
) -> LeadFilterParams:
    """Parses and validates CSV export filter/sort parameters without dashboard pagination."""
    return _build_filter_params(
        status_filter=status_param,
        score_filter=score_param,
        date_from=date_from,
        date_to=date_to,
        sort=sort,
        order=order,
    )


@router.get(
    "",
    response_model=LeadListResponse,
    status_code=status.HTTP_200_OK,
    summary="List captured leads for the authenticated business",
)
async def list_leads(
    filters: LeadFilterParams = Depends(get_lead_list_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> LeadListResponse:
    """Returns paginated, filtered, and sorted leads scoped to the owner's business."""
    business, _ = business_and_member
    try:
        return await lead_service.list_leads(
            db,
            business_id=business.id,
            filters=filters,
        )
    except HTTPException:
        raise
    except (LeadValidationError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid lead filter parameters.",
        ) from exc
    except Exception as exc:
        logger.exception(f"Failed listing leads for business_id={business.id}: {type(exc).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve leads right now.",
        ) from exc


# IMPORTANT: Static '/export' route MUST be registered before '/{lead_id}'
# so '/api/v1/leads/export' is never parsed as a UUID path parameter.
@router.get(
    "/export",
    status_code=status.HTTP_200_OK,
    summary="Export tenant leads as a streamed UTF-8 CSV file",
)
async def export_leads_csv(
    filters: LeadFilterParams = Depends(get_lead_export_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Streams formula-safe UTF-8 CSV of matching tenant leads after owner auth & rate limiting."""
    business, membership = business_and_member

    await enforce_lead_export_rate_limit(
        membership.user_id,
        business.id,
        redis_client=None,
    )

    csv_stream = lead_service.export_leads_csv(
        db,
        business_id=business.id,
        filters=filters,
    )

    return StreamingResponse(
        csv_stream,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="leads.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{lead_id}",
    response_model=LeadResponse,
    status_code=status.HTTP_200_OK,
    summary="Retrieve a single lead belonging to the authenticated business",
)
async def get_lead(
    lead_id: uuid.UUID,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> LeadResponse:
    """Retrieves a single tenant-scoped lead by ID, returning 404 if absent or cross-tenant."""
    business, _ = business_and_member
    try:
        lead = await lead_service.get_lead(
            db,
            business_id=business.id,
            lead_id=lead_id,
        )
        return LeadResponse.model_validate(lead)
    except HTTPException:
        raise
    except LeadNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        ) from exc
    except (LeadValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid lead identifier.",
        ) from exc
    except Exception as exc:
        logger.exception(f"Failed retrieving lead_id={lead_id} for business_id={business.id}: {type(exc).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve lead details right now.",
        ) from exc


@router.patch(
    "/{lead_id}",
    response_model=LeadResponse,
    status_code=status.HTTP_200_OK,
    summary="Update a lead lifecycle status",
)
async def update_lead_status(
    lead_id: uuid.UUID,
    payload: LeadStatusUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> LeadResponse:
    """Updates only the lifecycle status of a tenant-owned lead ('new', 'contacted', 'qualified', 'converted', 'lost')."""
    business, _ = business_and_member
    try:
        updated = await lead_service.update_lead_status(
            db,
            business_id=business.id,
            lead_id=lead_id,
            payload=payload,
        )
        return LeadResponse.model_validate(updated)
    except HTTPException:
        raise
    except LeadNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Lead not found.",
        ) from exc
    except (LeadValidationError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid lead status update request.",
        ) from exc
    except Exception as exc:
        logger.exception(f"Failed updating lead status lead_id={lead_id} business_id={business.id}: {type(exc).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to update lead status right now.",
        ) from exc
