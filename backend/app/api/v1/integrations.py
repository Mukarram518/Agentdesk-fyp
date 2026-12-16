"""Google Calendar and WhatsApp owner integration endpoints (Phases 10-11)."""

from typing import Literal, Optional, Tuple
from urllib.parse import urlencode
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import get_optional_current_user
from app.api.dependencies.business import require_business_owner
from app.core.config import get_settings
from app.core.database import get_db
from app.core.rate_limit import (
    enforce_google_calendar_callback_rate_limit,
    enforce_google_calendar_rate_limit,
    enforce_whatsapp_integration_rate_limit,
)
from app.models.business import Business
from app.models.business_member import BusinessMember
from app.models.user import User
from app.schemas.google_calendar import (
    GoogleCalendarCallbackResponse,
    GoogleCalendarConnectResponse,
    GoogleCalendarDisconnectResponse,
    GoogleCalendarListResponse,
    GoogleCalendarSelectRequest,
    GoogleCalendarSelectResponse,
    GoogleCalendarStatusResponse,
)
from app.schemas.whatsapp_integration import (
    WhatsAppConnectRequest,
    WhatsAppConnectResponse,
    WhatsAppDisconnectResponse,
    WhatsAppIntegrationStatusResponse,
)
from app.services.google_calendar_service import (
    GoogleCalendarIntegrationError,
    google_calendar_service,
)
from app.services.whatsapp_integration_service import (
    WhatsAppIntegrationError,
    WhatsAppIntegrationService,
    whatsapp_integration_service,
)

router = APIRouter()


def _raise_http_from_integration_error(exc: GoogleCalendarIntegrationError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


def _raise_http_from_whatsapp_error(exc: WhatsAppIntegrationError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


@router.get(
    "/google-calendar/connect",
    response_model=GoogleCalendarConnectResponse,
    status_code=status.HTTP_200_OK,
    summary="Start Google Calendar OAuth consent flow for the owner's business",
)
async def connect_google_calendar(
    redirect: bool = Query(
        default=False,
        description="If true, responds with HTTP 302 redirect to Google OAuth consent screen.",
    ),
    callback_mode: Optional[Literal["json", "redirect"]] = Query(
        default=None,
        description="Optional callback response mode ('json' or 'redirect').",
    ),
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
):
    """Generates a single-use Redis-bound Google Calendar OAuth URL for the owner."""
    business, membership = business_and_member
    await enforce_google_calendar_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    response_mode = callback_mode if callback_mode is not None else ("redirect" if redirect else "json")
    try:
        result = await google_calendar_service.create_connect_url(
            user_id=membership.user_id,
            business_id=business.id,
            response_mode=response_mode,
        )
    except GoogleCalendarIntegrationError as exc:
        _raise_http_from_integration_error(exc)

    if redirect:
        return RedirectResponse(url=result.authorization_url, status_code=status.HTTP_302_FOUND)
    return result


@router.get(
    "/google-calendar/callback",
    response_model=GoogleCalendarCallbackResponse,
    status_code=status.HTTP_200_OK,
    summary="Handle Google Calendar OAuth callback",
)
async def google_calendar_callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Validates single-use state, revalidates owner access, exchanges code, and stores encrypted token."""
    await enforce_google_calendar_callback_rate_limit(request)
    try:
        result, response_mode = await google_calendar_service.handle_oauth_callback(
            db,
            code=code,
            state=state,
            oauth_error=error,
            authenticated_user_id=current_user.id if current_user is not None else None,
        )
    except GoogleCalendarIntegrationError as exc:
        if exc.response_mode == "redirect":
            settings = get_settings()
            frontend_base = settings.FRONTEND_URL.rstrip("/")
            safe_query = urlencode(
                {
                    "google_calendar": "error",
                    "reason": exc.error_code,
                }
            )
            return RedirectResponse(
                url=f"{frontend_base}/appointments/settings?{safe_query}",
                status_code=status.HTTP_302_FOUND,
            )
        _raise_http_from_integration_error(exc)

    if response_mode == "redirect":
        settings = get_settings()
        frontend_base = settings.FRONTEND_URL.rstrip("/")
        return RedirectResponse(
            url=f"{frontend_base}/appointments/settings?google_calendar=connected",
            status_code=status.HTTP_302_FOUND,
        )
    return result


@router.get(
    "/google-calendar/status",
    response_model=GoogleCalendarStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get Google Calendar connection status for the owner's business",
)
async def get_google_calendar_status(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> GoogleCalendarStatusResponse:
    """Returns safe non-secret Google Calendar connection metadata."""
    business, membership = business_and_member
    await enforce_google_calendar_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    try:
        return await google_calendar_service.get_status(db, business_id=business.id)
    except GoogleCalendarIntegrationError as exc:
        _raise_http_from_integration_error(exc)


@router.get(
    "/google-calendar/calendars",
    response_model=GoogleCalendarListResponse,
    status_code=status.HTTP_200_OK,
    summary="List accessible calendars from the connected Google account",
)
async def list_google_calendars(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> GoogleCalendarListResponse:
    """Lists accessible calendars for the business's connected Google Calendar account."""
    business, membership = business_and_member
    await enforce_google_calendar_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    try:
        return await google_calendar_service.list_calendars(db, business_id=business.id)
    except GoogleCalendarIntegrationError as exc:
        _raise_http_from_integration_error(exc)


@router.post(
    "/google-calendar/select",
    response_model=GoogleCalendarSelectResponse,
    status_code=status.HTTP_200_OK,
    summary="Select which Google Calendar to bind to the owner's business",
)
async def select_google_calendar(
    payload: GoogleCalendarSelectRequest,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> GoogleCalendarSelectResponse:
    """Validates and persists the selected Google Calendar ID for the business."""
    business, membership = business_and_member
    await enforce_google_calendar_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        return await google_calendar_service.select_calendar(
            db,
            business_id=business.id,
            calendar_id=payload.calendar_id,
        )
    except GoogleCalendarIntegrationError as exc:
        _raise_http_from_integration_error(exc)


@router.post(
    "/google-calendar/disconnect",
    response_model=GoogleCalendarDisconnectResponse,
    status_code=status.HTTP_200_OK,
    summary="Disconnect Google Calendar from the owner's business",
)
async def disconnect_google_calendar(
    request: Request,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
) -> GoogleCalendarDisconnectResponse:
    """Clears stored Google Calendar credentials and calendar selection while keeping local appointments."""
    business, membership = business_and_member
    await enforce_google_calendar_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        return await google_calendar_service.disconnect(
            db,
            business_id=business.id,
            arq_pool=getattr(request.app.state, "arq_pool", None),
        )
    except GoogleCalendarIntegrationError as exc:
        _raise_http_from_integration_error(exc)


@router.get(
    "/whatsapp/status",
    response_model=WhatsAppIntegrationStatusResponse,
    status_code=status.HTTP_200_OK,
    summary="Get WhatsApp Cloud API connection status for the owner's business",
)
async def get_whatsapp_integration_status(
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
    service: WhatsAppIntegrationService = Depends(lambda: whatsapp_integration_service),
) -> WhatsAppIntegrationStatusResponse:
    """Return non-secret WhatsApp integration metadata for the authenticated owner's business."""
    business, membership = business_and_member
    await enforce_whatsapp_integration_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=False,
    )
    try:
        return await service.get_status(db, business_id=business.id)
    except WhatsAppIntegrationError as exc:
        _raise_http_from_whatsapp_error(exc)


@router.post(
    "/whatsapp/connect",
    response_model=WhatsAppConnectResponse,
    status_code=status.HTTP_200_OK,
    summary="Connect or update WhatsApp Cloud API credentials for the owner's business",
)
async def connect_whatsapp_integration(
    payload: WhatsAppConnectRequest,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
    service: WhatsAppIntegrationService = Depends(lambda: whatsapp_integration_service),
) -> WhatsAppConnectResponse:
    """Validate and encrypt WhatsApp Cloud API credentials bound to the authenticated owner's business."""
    business, membership = business_and_member
    await enforce_whatsapp_integration_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        return await service.connect(db, business_id=business.id, payload=payload)
    except WhatsAppIntegrationError as exc:
        _raise_http_from_whatsapp_error(exc)


@router.post(
    "/whatsapp/disconnect",
    response_model=WhatsAppDisconnectResponse,
    status_code=status.HTTP_200_OK,
    summary="Disconnect WhatsApp Cloud API from the owner's business",
)
async def disconnect_whatsapp_integration(
    request: Request,
    business_and_member: Tuple[Business, BusinessMember] = Depends(require_business_owner),
    db: AsyncSession = Depends(get_db),
    service: WhatsAppIntegrationService = Depends(lambda: whatsapp_integration_service),
) -> WhatsAppDisconnectResponse:
    """Disable WhatsApp integration and clear stored access credentials while keeping local history."""
    business, membership = business_and_member
    await enforce_whatsapp_integration_rate_limit(
        membership.user_id,
        business.id,
        is_mutation=True,
    )
    try:
        return await service.disconnect(
            db,
            business_id=business.id,
            arq_pool=getattr(request.app.state, "arq_pool", None),
        )
    except WhatsAppIntegrationError as exc:
        _raise_http_from_whatsapp_error(exc)
