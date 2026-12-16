"""Owner Appointment API endpoints (Phase 9)."""

from datetime import date, datetime
from typing import Optional, Tuple
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.business import require_business_owner
from app.core.database import get_db
from app.core.logging import logger
from app.core.rate_limit import enforce_appointment_rate_limit
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.schemas.appointment import (
    AppointmentAvailabilityResponse,
    AppointmentCancelRequest,
    AppointmentCreate,
    AppointmentFilterParams,
    AppointmentListResponse,
    AppointmentResponse,
    AppointmentSortField,
    AppointmentUpdate,
    SortOrder,
)
from app.services.appointment_service import (
    AppointmentCalendarSyncError,
    AppointmentConflictError,
    AppointmentNotFoundError,
    AppointmentOutsideOperatingHoursError,
    AppointmentPastTimeError,
    AppointmentTransitionError,
    AppointmentValidationError,
    appointment_service,
)

router = APIRouter()


def get_appointment_list_filters(
    appointment_status: Optional[str] = Query(default=None, alias="status"),
    date_from: Optional[datetime] = Query(default=None),
    date_to: Optional[datetime] = Query(default=None),
    sort: str = Query(default=AppointmentSortField.SCHEDULED_AT.value),
    order: str = Query(default=SortOrder.ASC.value),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
) -> AppointmentFilterParams:
    """Builds and validates appointment listing query parameters."""
    try:
        return AppointmentFilterParams(
            status=appointment_status,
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
            detail="Invalid appointment filter parameters.",
        ) from exc


@router.get(
    "",
    response_model=AppointmentListResponse,
    status_code=status.HTTP_200_OK,
    summary="List tenant-scoped appointments for the owner's business",
)
async def list_appointments(
    filters: AppointmentFilterParams = Depends(get_appointment_list_filters),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentListResponse:
    """Lists owner-scoped appointments with filtering, sorting, and pagination."""
    business, _ = business_and_member
    try:
        return await appointment_service.list_appointments(
            db,
            business_id=business.id,
            filters=filters,
        )
    except HTTPException:
        raise
    except (AppointmentValidationError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed listing appointments for business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve appointments right now.",
        ) from exc


@router.get(
    "/availability",
    response_model=AppointmentAvailabilityResponse,
    status_code=status.HTTP_200_OK,
    summary="Get available appointment slots for a date",
)
async def get_appointment_availability(
    target_date: date = Query(..., alias="date", description="Local calendar date (YYYY-MM-DD)."),
    duration_minutes: Optional[int] = Query(
        default=None,
        gt=0,
        description="Optional positive slot duration in minutes.",
    ),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentAvailabilityResponse:
    """Computes available booking slots using the business timezone, operating hours, and active bookings."""
    business, membership = business_and_member
    await enforce_appointment_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    try:
        return await appointment_service.get_availability(
            db,
            business_id=business.id,
            target_date=target_date,
            duration_minutes=duration_minutes,
        )
    except HTTPException:
        raise
    except AppointmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business not found.",
        ) from exc
    except AppointmentCalendarSyncError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc.message),
        ) from exc
    except (AppointmentValidationError, ValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed computing availability for business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve availability right now.",
        ) from exc


@router.get(
    "/{appointment_id}",
    response_model=AppointmentResponse,
    status_code=status.HTTP_200_OK,
    summary="Get appointment detail by ID",
)
async def get_appointment(
    appointment_id: uuid.UUID,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentResponse:
    """Retrieves a single appointment strictly scoped to the owner's business."""
    business, _ = business_and_member
    try:
        appointment = await appointment_service.get_appointment(
            db,
            business_id=business.id,
            appointment_id=appointment_id,
        )
        return AppointmentResponse.model_validate(appointment)
    except HTTPException:
        raise
    except AppointmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        ) from exc
    except (AppointmentValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed retrieving appointment_id={appointment_id} business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to retrieve appointment details right now.",
        ) from exc


@router.post(
    "",
    response_model=AppointmentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create an appointment",
)
async def create_appointment(
    request: Request,
    payload: AppointmentCreate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentResponse:
    """Creates a local appointment within business operating hours under concurrency protection."""
    business, membership = business_and_member
    await enforce_appointment_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        appointment = await appointment_service.create_appointment(
            db,
            business_id=business.id,
            payload=payload,
            arq_pool=getattr(request.app.state, "arq_pool", None),
        )
        return AppointmentResponse.model_validate(appointment)
    except HTTPException:
        raise
    except AppointmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Business not found.",
        ) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc.message),
        ) from exc
    except AppointmentCalendarSyncError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc.message),
        ) from exc
    except (
        AppointmentOutsideOperatingHoursError,
        AppointmentPastTimeError,
        AppointmentValidationError,
        ValidationError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed creating appointment for business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to create appointment right now.",
        ) from exc


@router.patch(
    "/{appointment_id}",
    response_model=AppointmentResponse,
    status_code=status.HTTP_200_OK,
    summary="Update, reschedule, or transition an appointment",
)
async def update_appointment(
    appointment_id: uuid.UUID,
    request: Request,
    payload: AppointmentUpdate,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentResponse:
    """Updates appointment details, reschedules slot, or transitions permitted lifecycle status."""
    business, membership = business_and_member
    await enforce_appointment_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        updated = await appointment_service.update_appointment(
            db,
            business_id=business.id,
            appointment_id=appointment_id,
            payload=payload,
            arq_pool=getattr(request.app.state, "arq_pool", None),
        )
        return AppointmentResponse.model_validate(updated)
    except HTTPException:
        raise
    except AppointmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        ) from exc
    except AppointmentConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc.message),
        ) from exc
    except AppointmentCalendarSyncError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc.message),
        ) from exc
    except (
        AppointmentOutsideOperatingHoursError,
        AppointmentPastTimeError,
        AppointmentTransitionError,
        AppointmentValidationError,
        ValidationError,
        ValueError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed updating appointment_id={appointment_id} business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to update appointment right now.",
        ) from exc


@router.post(
    "/{appointment_id}/cancel",
    response_model=AppointmentResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel an active appointment",
)
async def cancel_appointment(
    appointment_id: uuid.UUID,
    request: Request,
    payload: Optional[AppointmentCancelRequest] = None,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> AppointmentResponse:
    """Cancels a pending, confirmed, or rescheduled appointment and frees its slot."""
    _ = payload
    business, membership = business_and_member
    await enforce_appointment_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        cancelled = await appointment_service.cancel_appointment(
            db,
            business_id=business.id,
            appointment_id=appointment_id,
            arq_pool=getattr(request.app.state, "arq_pool", None),
        )
        return AppointmentResponse.model_validate(cancelled)
    except HTTPException:
        raise
    except AppointmentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Appointment not found.",
        ) from exc
    except AppointmentCalendarSyncError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc.message),
        ) from exc
    except (AppointmentTransitionError, AppointmentValidationError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except Exception as exc:
        logger.exception(
            f"Failed cancelling appointment_id={appointment_id} business_id={business.id}: {type(exc).__name__}"
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to cancel appointment right now.",
        ) from exc
