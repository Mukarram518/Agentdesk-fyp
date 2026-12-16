"""Appointment service orchestrating availability, booking, rescheduling, cancellation, and ownership (Phase 9)."""

from datetime import date, datetime, time, timedelta, timezone
from typing import Any, List, Optional, Tuple
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AgentDeskException
from app.core.logging import logger
from app.core.validators import (
    MAX_APPOINTMENT_DURATION_MINUTES,
    are_phone_numbers_equivalent,
)
from app.models.appointment import (
    Appointment,
    AppointmentStatus,
    NON_BLOCKING_APPOINTMENT_STATUSES,
    PERMITTED_APPOINTMENT_STATUS_TRANSITIONS,
)
from app.models.business import Business, WEEKDAY_KEYS
from app.models.notification import NotificationEventType
from app.providers.calendar import (
    CalendarAuthenticationError,
    CalendarAvailabilityRequest,
    CalendarConfigurationError,
    CalendarConflictError,
    CalendarCredentials,
    CalendarEventCancelRequest,
    CalendarEventCreateRequest,
    CalendarEventUpdateRequest,
    CalendarPermissionError,
    CalendarProvider,
    CalendarProviderError,
    CalendarRateLimitError,
    CalendarTimeoutError,
    CalendarUnavailableError,
    CalendarValidationError,
    get_calendar_provider,
)
from app.repositories.appointment_repository import (
    AppointmentCrossTenantConversationError,
    AppointmentOverlapError,
    AppointmentRepository,
    appointment_repository as default_appointment_repository,
)
from app.repositories.business_repository import (
    BusinessRepository,
    business_repository as default_business_repository,
)
from app.repositories.conversation_repository import (
    ConversationRepository,
    conversation_repository as default_conversation_repository,
)
from app.schemas.appointment import (
    AppointmentAvailabilityResponse,
    AppointmentCreate,
    AppointmentFilterParams,
    AppointmentListResponse,
    AppointmentResponse,
    AppointmentSortField,
    AppointmentUpdate,
    AvailabilitySlot,
    SortOrder,
)
from app.services.lead_scoring import _sanitize_preserving_unicode, validate_contact
from app.services.notification_service import notification_service


class AppointmentServiceError(AgentDeskException):
    """Base domain exception for AppointmentService operations."""


class AppointmentNotFoundError(AppointmentServiceError):
    """Raised when a target appointment or business cannot be found in tenant scope."""

    def __init__(self, message: str = "Appointment not found or access denied.") -> None:
        super().__init__(message, status_code=404)


class AppointmentConflictError(AppointmentServiceError):
    """Raised when an active appointment overlaps another active booking."""

    def __init__(
        self,
        message: str = "Requested appointment time overlaps an existing active appointment.",
    ) -> None:
        super().__init__(message, status_code=409)


class AppointmentOutsideOperatingHoursError(AppointmentServiceError):
    """Raised when a requested slot falls on a closed day or outside operating hours."""

    def __init__(
        self,
        message: str = "Requested appointment time is outside business operating hours.",
    ) -> None:
        super().__init__(message, status_code=422)


class AppointmentPastTimeError(AppointmentServiceError):
    """Raised when a booking or reschedule targets a time in the past."""

    def __init__(self, message: str = "Appointment time must be in the future.") -> None:
        super().__init__(message, status_code=422)


class AppointmentTransitionError(AppointmentServiceError):
    """Raised when a requested appointment status transition or edit is disallowed."""

    def __init__(self, message: str = "Requested appointment status transition is not permitted.") -> None:
        super().__init__(message, status_code=422)


class AppointmentOwnershipError(AppointmentServiceError):
    """Raised when customer conversation or contact ownership verification fails."""

    def __init__(
        self,
        message: str = "Appointment ownership verification failed for this conversation and contact.",
    ) -> None:
        super().__init__(message, status_code=403)


class AppointmentValidationError(ValueError, AppointmentServiceError):
    """Raised when appointment arguments or contact details fail validation."""

    def __init__(self, message: str) -> None:
        ValueError.__init__(self, message)
        AppointmentServiceError.__init__(self, message, status_code=422)


class AppointmentCalendarSyncError(AppointmentServiceError):
    """Raised when Google Calendar availability lookup or event sync fails."""

    def __init__(
        self,
        message: str = "Unable to synchronize with connected Google Calendar.",
        *,
        status_code: int = 502,
    ) -> None:
        super().__init__(message, status_code=status_code)


def _is_real_async_session(db: Any) -> bool:
    """Identifies a live SQLAlchemy AsyncSession vs unit-test mocks."""
    return isinstance(db, AsyncSession) and not hasattr(db, "_mock_name")


def _validate_uuid_arg(value: Any, *, field_name: str) -> uuid.UUID:
    if not value or not isinstance(value, uuid.UUID):
        raise AppointmentValidationError(f"A valid {field_name} UUID is required.")
    return value


def _validate_positive_duration(value: Any) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
        or value > MAX_APPOINTMENT_DURATION_MINUTES
    ):
        raise AppointmentValidationError(
            f"duration_minutes must be an integer between 1 and {MAX_APPOINTMENT_DURATION_MINUTES}."
        )
    return value


def _normalize_utc(dt: datetime, *, field_name: str = "scheduled_at") -> datetime:
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise AppointmentValidationError(f"{field_name} must be a timezone-aware datetime.")
    return dt.astimezone(timezone.utc)


def _normalize_customer_contacts(
    *,
    customer_phone: Optional[str],
    customer_email: Optional[str],
    require_at_least_one: bool = True,
) -> Tuple[Optional[str], Optional[str]]:
    norm_phone: Optional[str] = None
    norm_email: Optional[str] = None

    if customer_phone is not None:
        cleaned_phone = _sanitize_preserving_unicode(
            customer_phone,
            field_name="customer_phone",
            max_length=64,
        )
        if cleaned_phone is not None:
            phone_res = validate_contact(cleaned_phone)
            if not phone_res.is_valid or phone_res.contact_type != "phone" or not phone_res.normalized_contact:
                raise AppointmentValidationError(
                    phone_res.reason or "customer_phone must be a valid phone number."
                )
            norm_phone = phone_res.normalized_contact

    if customer_email is not None:
        cleaned_email = _sanitize_preserving_unicode(
            customer_email,
            field_name="customer_email",
            max_length=255,
        )
        if cleaned_email is not None:
            email_res = validate_contact(cleaned_email)
            if not email_res.is_valid or email_res.contact_type != "email" or not email_res.normalized_contact:
                raise AppointmentValidationError(
                    email_res.reason or "customer_email must be a valid email address."
                )
            norm_email = email_res.normalized_contact

    if require_at_least_one and norm_phone is None and norm_email is None:
        raise AppointmentValidationError(
            "At least one valid customer_phone or customer_email is required."
        )

    return norm_phone, norm_email


def _extract_filter_query_kwargs(filters: AppointmentFilterParams) -> dict[str, Any]:
    status_val = (
        filters.status.value
        if isinstance(filters.status, AppointmentStatus)
        else filters.status
    )
    sort_val = (
        filters.sort.value
        if isinstance(filters.sort, AppointmentSortField)
        else str(filters.sort)
    )
    order_val = (
        filters.order.value
        if isinstance(filters.order, SortOrder)
        else str(filters.order)
    )
    return {
        "status": status_val,
        "date_from": filters.date_from,
        "date_to": filters.date_to,
        "sort": sort_val,
        "order": order_val,
    }


def _subtract_interval(
    busy_start: datetime,
    busy_end: datetime,
    ignore_start: datetime,
    ignore_end: datetime,
) -> List[Tuple[datetime, datetime]]:
    """Subtract `[ignore_start, ignore_end)` from `[busy_start, busy_end)` to avoid self-conflict."""
    if busy_end <= ignore_start or busy_start >= ignore_end:
        return [(busy_start, busy_end)]
    remainders: List[Tuple[datetime, datetime]] = []
    if busy_start < ignore_start:
        remainders.append((busy_start, ignore_start))
    if busy_end > ignore_end:
        remainders.append((ignore_end, busy_end))
    return remainders


def _build_calendar_event_details(
    *,
    customer_name: str,
    service: Optional[str],
) -> Tuple[str, str]:
    summary = f"{service} — {customer_name}" if service else f"Appointment — {customer_name}"
    description_parts = [f"Customer: {customer_name}"]
    if service:
        description_parts.append(f"Service: {service}")
    return summary, "\n".join(description_parts)


class AppointmentService:
    """Service coordinating tenant-scoped appointment scheduling, lifecycle rules, and optional Calendar sync."""

    def __init__(
        self,
        appointment_repo: Optional[AppointmentRepository] = None,
        business_repo: Optional[BusinessRepository] = None,
        conversation_repo: Optional[ConversationRepository] = None,
        calendar_provider: Optional[CalendarProvider] = None,
    ) -> None:
        self.appointment_repo = appointment_repo or default_appointment_repository
        self.business_repo = business_repo or default_business_repository
        self.conversation_repo = conversation_repo or default_conversation_repository
        self.calendar_provider = calendar_provider

    def _resolve_calendar_provider(self) -> CalendarProvider:
        if self.calendar_provider is not None:
            return self.calendar_provider
        return get_calendar_provider()

    def _get_calendar_credentials(self, business: Business) -> Optional[CalendarCredentials]:
        refresh_token = getattr(business, "google_refresh_token", None)
        calendar_id = getattr(business, "google_calendar_id", None)
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            return None
        if not isinstance(calendar_id, str) or not calendar_id.strip():
            return None
        account_email = getattr(business, "google_calendar_account_email", None)
        return CalendarCredentials(
            business_id=business.id,
            encrypted_refresh_token=refresh_token,
            calendar_id=calendar_id.strip(),
            account_email=account_email if isinstance(account_email, str) else None,
        )

    def _map_calendar_error(self, exc: CalendarProviderError) -> AppointmentServiceError:
        if isinstance(exc, CalendarConflictError):
            return AppointmentConflictError(
                "Requested appointment time conflicts with an existing Google Calendar event."
            )
        if isinstance(exc, CalendarValidationError):
            return AppointmentValidationError(str(exc))
        if isinstance(exc, CalendarAuthenticationError):
            return AppointmentCalendarSyncError(
                "Connected Google Calendar credentials are invalid or revoked. Please reconnect Google Calendar.",
                status_code=503,
            )
        if isinstance(exc, CalendarPermissionError):
            return AppointmentCalendarSyncError(
                "Connected Google account lacks permission for the selected calendar.",
                status_code=503,
            )
        if isinstance(exc, CalendarRateLimitError):
            return AppointmentCalendarSyncError(
                "Google Calendar rate limit exceeded. Please try again shortly.",
                status_code=429,
            )
        if isinstance(exc, CalendarTimeoutError):
            return AppointmentCalendarSyncError(
                "Google Calendar request timed out.",
                status_code=504,
            )
        if isinstance(exc, (CalendarUnavailableError, CalendarConfigurationError)):
            return AppointmentCalendarSyncError(
                "Google Calendar service is temporarily unavailable.",
                status_code=503,
            )
        return AppointmentCalendarSyncError(
            "Unable to synchronize with connected Google Calendar.",
            status_code=502,
        )

    async def _fetch_google_busy_ranges(
        self,
        *,
        business: Business,
        credentials: CalendarCredentials,
        start_utc: datetime,
        end_utc: datetime,
        ignore_interval_utc: Optional[Tuple[datetime, datetime]] = None,
    ) -> List[Tuple[datetime, datetime]]:
        provider = self._resolve_calendar_provider()
        try:
            avail = await provider.get_availability(
                credentials,
                CalendarAvailabilityRequest(
                    business_id=business.id,
                    calendar_id=credentials.calendar_id,
                    start_at=start_utc,
                    end_at=end_utc,
                    timezone=business.timezone,
                ),
            )
        except CalendarProviderError as exc:
            raise self._map_calendar_error(exc) from exc

        ranges: List[Tuple[datetime, datetime]] = []
        for interval in avail.busy_intervals:
            b_start = interval.start_at.astimezone(timezone.utc)
            b_end = interval.end_at.astimezone(timezone.utc)
            if ignore_interval_utc is not None:
                ranges.extend(
                    _subtract_interval(
                        b_start,
                        b_end,
                        ignore_interval_utc[0],
                        ignore_interval_utc[1],
                    )
                )
            else:
                ranges.append((b_start, b_end))
        return ranges

    async def _ensure_no_google_conflict(
        self,
        *,
        business: Business,
        credentials: Optional[CalendarCredentials],
        scheduled_at_utc: datetime,
        duration_minutes: int,
        ignore_interval_utc: Optional[Tuple[datetime, datetime]] = None,
    ) -> None:
        if credentials is None:
            return
        end_utc = scheduled_at_utc + timedelta(minutes=duration_minutes)
        busy_ranges = await self._fetch_google_busy_ranges(
            business=business,
            credentials=credentials,
            start_utc=scheduled_at_utc,
            end_utc=end_utc,
            ignore_interval_utc=ignore_interval_utc,
        )
        if any(scheduled_at_utc < b_end and end_utc > b_start for b_start, b_end in busy_ranges):
            raise AppointmentConflictError(
                "Requested appointment time conflicts with an existing Google Calendar event."
            )

    async def _compensate_cancel_google_event(
        self,
        *,
        credentials: CalendarCredentials,
        event_id: str,
    ) -> None:
        provider = self._resolve_calendar_provider()
        try:
            await provider.cancel_event(
                credentials,
                CalendarEventCancelRequest(
                    business_id=credentials.business_id,
                    calendar_id=credentials.calendar_id,
                    event_id=event_id,
                ),
            )
        except Exception as comp_exc:
            logger.error(
                f"Compensating Google event cancellation failed: business_id={credentials.business_id} "
                f"error_type={type(comp_exc).__name__}"
            )

    async def _compensate_restore_google_event(
        self,
        *,
        credentials: CalendarCredentials,
        event_id: str,
        summary: str,
        description: str,
        start_at_utc: datetime,
        end_at_utc: datetime,
        timezone_name: str,
    ) -> None:
        provider = self._resolve_calendar_provider()
        try:
            await provider.update_event(
                credentials,
                CalendarEventUpdateRequest(
                    business_id=credentials.business_id,
                    calendar_id=credentials.calendar_id,
                    event_id=event_id,
                    summary=summary,
                    description=description,
                    start_at=start_at_utc,
                    end_at=end_at_utc,
                    timezone=timezone_name,
                ),
            )
        except Exception as comp_exc:
            logger.error(
                f"Compensating Google event restoration failed: business_id={credentials.business_id} "
                f"error_type={type(comp_exc).__name__}"
            )

    async def _commit_short_transaction(self, db: Any, appointment: Appointment) -> Appointment:
        if _is_real_async_session(db):
            await db.commit()
            await db.refresh(appointment)
        elif hasattr(db, "commit") and callable(db.commit):
            res = db.commit()
            if hasattr(res, "__await__"):
                await res
        return appointment

    async def _rollback_on_error(self, db: Any) -> None:
        if _is_real_async_session(db):
            await db.rollback()
        elif hasattr(db, "rollback") and callable(db.rollback):
            res = db.rollback()
            if hasattr(res, "__await__"):
                await res

    async def _get_active_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Business:
        _validate_uuid_arg(business_id, field_name="business_id")
        business = await self.business_repo.get_by_id(
            db,
            business_id=business_id,
            only_active=True,
        )
        if business is None:
            raise AppointmentNotFoundError("Business not found or inactive.")
        return business

    def _validate_slot_within_business_schedule(
        self,
        *,
        business: Business,
        scheduled_at_utc: datetime,
        duration_minutes: int,
        now_utc: datetime,
    ) -> None:
        if scheduled_at_utc <= now_utc:
            raise AppointmentPastTimeError("Appointment time must be in the future.")

        tz = ZoneInfo(business.timezone)
        start_local = scheduled_at_utc.astimezone(tz)
        end_utc = scheduled_at_utc + timedelta(minutes=duration_minutes)

        weekday_key = WEEKDAY_KEYS[start_local.weekday()]
        day_schedule = (business.operating_hours or {}).get(weekday_key)
        if not isinstance(day_schedule, dict) or not day_schedule.get("is_open"):
            raise AppointmentOutsideOperatingHoursError(
                f"Business is closed on {weekday_key.capitalize()}."
            )

        local_date = start_local.date()
        for interval in day_schedule.get("intervals") or []:
            open_time = time.fromisoformat(interval["open"])
            close_time = time.fromisoformat(interval["close"])
            iv_open_utc = datetime.combine(local_date, open_time, tzinfo=tz).astimezone(timezone.utc)
            iv_close_utc = datetime.combine(local_date, close_time, tzinfo=tz).astimezone(timezone.utc)
            if iv_open_utc <= scheduled_at_utc and end_utc <= iv_close_utc:
                return

        raise AppointmentOutsideOperatingHoursError(
            "Requested appointment time falls outside configured business operating hours."
        )

    async def _ensure_no_overlap(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        scheduled_at_utc: datetime,
        duration_minutes: int,
        exclude_appointment_id: Optional[uuid.UUID] = None,
    ) -> None:
        end_utc = scheduled_at_utc + timedelta(minutes=duration_minutes)
        blocking = await self.appointment_repo.list_blocking_in_range(
            db,
            business_id=business_id,
            start_utc=scheduled_at_utc,
            end_utc=end_utc,
            exclude_appointment_id=exclude_appointment_id,
        )
        if blocking:
            raise AppointmentConflictError()

    async def _verify_customer_ownership(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        appointment_id: uuid.UUID,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        for_update: bool = True,
    ) -> Appointment:
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(conversation_id, field_name="conversation_id")
        _validate_uuid_arg(appointment_id, field_name="appointment_id")

        norm_phone, norm_email = _normalize_customer_contacts(
            customer_phone=customer_phone,
            customer_email=customer_email,
            require_at_least_one=True,
        )

        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise AppointmentOwnershipError(
                "Conversation does not belong to the authorized business."
            )

        appointment = await self.appointment_repo.get_by_id(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
            for_update=for_update,
        )
        if appointment is None:
            raise AppointmentNotFoundError()

        if appointment.conversation_id is None or appointment.conversation_id != conversation_id:
            raise AppointmentOwnershipError(
                "Appointment is not owned by this conversation."
            )

        phone_matched = norm_phone is not None and are_phone_numbers_equivalent(
            appointment.customer_phone, norm_phone
        )
        email_matched = norm_email is not None and appointment.customer_email == norm_email
        if not (phone_matched or email_matched):
            raise AppointmentOwnershipError(
                "Customer contact details do not match this appointment."
            )

        if (
            norm_phone is not None
            and appointment.customer_phone is not None
            and not are_phone_numbers_equivalent(appointment.customer_phone, norm_phone)
        ) or (
            norm_email is not None
            and appointment.customer_email is not None
            and appointment.customer_email != norm_email
        ):
            raise AppointmentOwnershipError(
                "Customer contact details do not match this appointment."
            )

        return appointment

    async def list_appointments(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        filters: Optional[AppointmentFilterParams] = None,
    ) -> AppointmentListResponse:
        """Lists tenant-scoped appointments with filtering, allowlisted sorting, and pagination."""
        _validate_uuid_arg(business_id, field_name="business_id")
        effective_filters = filters if filters is not None else AppointmentFilterParams()
        if not isinstance(effective_filters, AppointmentFilterParams):
            raise AppointmentValidationError("filters must be an AppointmentFilterParams instance.")

        query_kwargs = _extract_filter_query_kwargs(effective_filters)
        items, total = await self.appointment_repo.list_by_business(
            db,
            business_id=business_id,
            limit=effective_filters.limit,
            offset=effective_filters.offset,
            **query_kwargs,
        )
        return AppointmentListResponse(
            items=[AppointmentResponse.model_validate(item) for item in items],
            total=total,
            limit=effective_filters.limit,
            offset=effective_filters.offset,
        )

    async def get_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        appointment_id: uuid.UUID,
    ) -> Appointment:
        """Retrieves a single appointment strictly within the authorized business tenant."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(appointment_id, field_name="appointment_id")

        appointment = await self.appointment_repo.get_by_id(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
        )
        if appointment is None:
            raise AppointmentNotFoundError()
        return appointment

    async def get_availability(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        target_date: date,
        duration_minutes: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ) -> AppointmentAvailabilityResponse:
        """Computes available slots on `target_date` in the business's IANA timezone."""
        if not isinstance(target_date, date) or isinstance(target_date, datetime):
            raise AppointmentValidationError("target_date must be a calendar date (YYYY-MM-DD).")

        business = await self._get_active_business(db, business_id=business_id)
        effective_duration = (
            _validate_positive_duration(duration_minutes)
            if duration_minutes is not None
            else _validate_positive_duration(business.default_appointment_duration_minutes)
        )
        current_now = (
            _normalize_utc(now_utc, field_name="now_utc")
            if now_utc is not None
            else datetime.now(timezone.utc)
        )

        tz = ZoneInfo(business.timezone)
        weekday_key = WEEKDAY_KEYS[target_date.weekday()]
        day_schedule = (business.operating_hours or {}).get(weekday_key)
        intervals = (
            sorted((day_schedule.get("intervals") or []), key=lambda iv: iv["open"])
            if isinstance(day_schedule, dict) and day_schedule.get("is_open")
            else []
        )

        if not intervals:
            return AppointmentAvailabilityResponse(
                date=target_date,
                timezone=business.timezone,
                duration_minutes=effective_duration,
                is_open=False,
                slots=[],
            )

        utc_intervals: List[Tuple[datetime, datetime]] = []
        for interval in intervals:
            open_time = time.fromisoformat(interval["open"])
            close_time = time.fromisoformat(interval["close"])
            iv_open_utc = datetime.combine(target_date, open_time, tzinfo=tz).astimezone(timezone.utc)
            iv_close_utc = datetime.combine(target_date, close_time, tzinfo=tz).astimezone(timezone.utc)
            utc_intervals.append((iv_open_utc, iv_close_utc))

        day_start_utc = min(iv[0] for iv in utc_intervals)
        day_end_utc = max(iv[1] for iv in utc_intervals)
        blocking = await self.appointment_repo.list_blocking_in_range(
            db,
            business_id=business_id,
            start_utc=day_start_utc,
            end_utc=day_end_utc,
        )
        blocking_ranges = [
            (
                appt.scheduled_at.astimezone(timezone.utc),
                appt.scheduled_at.astimezone(timezone.utc) + timedelta(minutes=appt.duration_minutes),
            )
            for appt in blocking
        ]

        credentials = self._get_calendar_credentials(business)
        if credentials is not None:
            google_busy = await self._fetch_google_busy_ranges(
                business=business,
                credentials=credentials,
                start_utc=day_start_utc,
                end_utc=day_end_utc,
            )
            blocking_ranges.extend(google_busy)

        step = timedelta(minutes=effective_duration)
        available_slots: List[AvailabilitySlot] = []
        for iv_open_utc, iv_close_utc in utc_intervals:
            cursor = iv_open_utc
            while cursor + step <= iv_close_utc:
                slot_end = cursor + step
                if cursor > current_now and not any(
                    cursor < block_end and slot_end > block_start
                    for block_start, block_end in blocking_ranges
                ):
                    available_slots.append(
                        AvailabilitySlot(
                            start_at=cursor.astimezone(tz),
                            end_at=slot_end.astimezone(tz),
                        )
                    )
                cursor = slot_end

        return AppointmentAvailabilityResponse(
            date=target_date,
            timezone=business.timezone,
            duration_minutes=effective_duration,
            is_open=True,
            slots=available_slots,
        )

    async def create_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        payload: AppointmentCreate,
        conversation_id: Optional[uuid.UUID] = None,
        now_utc: Optional[datetime] = None,
        arq_pool: Optional[Any] = None,
    ) -> Appointment:
        """Creates an owner-initiated or verified local appointment under concurrency protection."""
        if not isinstance(payload, AppointmentCreate):
            raise AppointmentValidationError("payload must be an AppointmentCreate instance.")
        if conversation_id is not None:
            _validate_uuid_arg(conversation_id, field_name="conversation_id")

        business = await self._get_active_business(db, business_id=business_id)
        duration_minutes = (
            _validate_positive_duration(payload.duration_minutes)
            if payload.duration_minutes is not None
            else _validate_positive_duration(business.default_appointment_duration_minutes)
        )
        scheduled_at_utc = _normalize_utc(payload.scheduled_at)
        current_now = (
            _normalize_utc(now_utc, field_name="now_utc")
            if now_utc is not None
            else datetime.now(timezone.utc)
        )
        status_value = (
            payload.status.value
            if isinstance(payload.status, AppointmentStatus)
            else str(payload.status)
        )

        self._validate_slot_within_business_schedule(
            business=business,
            scheduled_at_utc=scheduled_at_utc,
            duration_minutes=duration_minutes,
            now_utc=current_now,
        )
        # Fast pre-check outside DB lock before calling external calendar providers
        await self._ensure_no_overlap(
            db,
            business_id=business_id,
            scheduled_at_utc=scheduled_at_utc,
            duration_minutes=duration_minutes,
        )

        credentials = self._get_calendar_credentials(business)
        created_google_event_id: Optional[str] = None
        if credentials is not None:
            await self._ensure_no_google_conflict(
                business=business,
                credentials=credentials,
                scheduled_at_utc=scheduled_at_utc,
                duration_minutes=duration_minutes,
            )
            provider = self._resolve_calendar_provider()
            summary, description = _build_calendar_event_details(
                customer_name=payload.customer_name,
                service=payload.service,
            )
            try:
                google_event = await provider.create_event(
                    credentials,
                    CalendarEventCreateRequest(
                        business_id=business_id,
                        calendar_id=credentials.calendar_id,
                        summary=summary,
                        description=description,
                        start_at=scheduled_at_utc,
                        end_at=scheduled_at_utc + timedelta(minutes=duration_minutes),
                        timezone=business.timezone,
                    ),
                )
            except CalendarProviderError as exc:
                raise self._map_calendar_error(exc) from exc
            created_google_event_id = google_event.event_id

        await self.appointment_repo.acquire_business_booking_lock(
            db,
            business_id=business_id,
        )
        notif_outbox_ids: List[uuid.UUID] = []
        try:
            await self._ensure_no_overlap(
                db,
                business_id=business_id,
                scheduled_at_utc=scheduled_at_utc,
                duration_minutes=duration_minutes,
            )
            appointment = await self.appointment_repo.create_appointment(
                db,
                business_id=business_id,
                conversation_id=conversation_id,
                customer_name=payload.customer_name,
                customer_phone=payload.customer_phone,
                customer_email=payload.customer_email,
                scheduled_at=scheduled_at_utc,
                duration_minutes=duration_minutes,
                service=payload.service,
                google_event_id=created_google_event_id,
                status=status_value,
            )
            if _is_real_async_session(db):
                notif_outbox_ids = await notification_service.record_event_in_tx(
                    db,
                    business_id=business_id,
                    event_type=NotificationEventType.BOOKING_CREATED.value,
                    severity="success",
                    title="New Appointment Booked",
                    message=(
                        f"{appointment.customer_name} booked an appointment for "
                        f"{appointment.scheduled_at.strftime('%Y-%m-%d %H:%M UTC')}."
                    ),
                    idempotency_key=f"booking_created:{appointment.id}",
                    link_url="/appointments",
                    resource_type="appointment",
                    resource_id=str(appointment.id),
                )
            appointment = await self._commit_short_transaction(db, appointment)
        except AppointmentConflictError:
            await self._rollback_on_error(db)
            if credentials is not None and created_google_event_id is not None:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=created_google_event_id,
                )
            raise
        except AppointmentOverlapError as exc:
            await self._rollback_on_error(db)
            if credentials is not None and created_google_event_id is not None:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=created_google_event_id,
                )
            raise AppointmentConflictError() from exc
        except AppointmentCrossTenantConversationError as exc:
            await self._rollback_on_error(db)
            if credentials is not None and created_google_event_id is not None:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=created_google_event_id,
                )
            raise AppointmentValidationError(str(exc)) from exc
        except IntegrityError as exc:
            await self._rollback_on_error(db)
            if credentials is not None and created_google_event_id is not None:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=created_google_event_id,
                )
            if AppointmentRepository._is_overlap_integrity_error(exc):
                raise AppointmentConflictError() from exc
            raise
        except Exception:
            await self._rollback_on_error(db)
            if credentials is not None and created_google_event_id is not None:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=created_google_event_id,
                )
            raise

        logger.info(
            f"Appointment created: appointment_id={appointment.id} business_id={business_id} "
            f"scheduled_at={appointment.scheduled_at.isoformat()} duration={appointment.duration_minutes} "
            f"status={appointment.status}"
        )
        if notif_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                notif_outbox_ids,
                arq_pool=arq_pool,
            )
        return appointment

    async def update_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        appointment_id: uuid.UUID,
        payload: AppointmentUpdate,
        now_utc: Optional[datetime] = None,
        arq_pool: Optional[Any] = None,
    ) -> Appointment:
        """Updates, reschedules, or transitions a tenant-owned appointment."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(appointment_id, field_name="appointment_id")
        if not isinstance(payload, AppointmentUpdate):
            raise AppointmentValidationError("payload must be an AppointmentUpdate instance.")

        business = await self._get_active_business(db, business_id=business_id)
        existing = await self.appointment_repo.get_by_id(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
            for_update=False,
        )
        if existing is None:
            raise AppointmentNotFoundError()

        fields_set = payload.model_fields_set
        has_schedule_fields = ("scheduled_at" in fields_set) or ("duration_minutes" in fields_set)
        existing_google_event_id = existing.google_event_id
        business_timezone = business.timezone
        old_start_utc = existing.scheduled_at.astimezone(timezone.utc)
        old_duration = existing.duration_minutes
        old_end_utc = old_start_utc + timedelta(minutes=old_duration)
        new_start_utc = (
            _normalize_utc(payload.scheduled_at)
            if "scheduled_at" in fields_set and payload.scheduled_at is not None
            else old_start_utc
        )
        new_duration = (
            _validate_positive_duration(payload.duration_minutes)
            if "duration_minutes" in fields_set and payload.duration_minutes is not None
            else old_duration
        )

        current_status = existing.status
        permitted_targets = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(current_status, frozenset())

        requested_status: Optional[str] = None
        if "status" in fields_set and payload.status is not None:
            requested_status = (
                payload.status.value
                if isinstance(payload.status, AppointmentStatus)
                else str(payload.status)
            )

        if has_schedule_fields:
            if AppointmentStatus.RESCHEDULED.value not in permitted_targets:
                raise AppointmentTransitionError(
                    f"Cannot reschedule an appointment in '{current_status}' status."
                )
            if requested_status is not None:
                if (
                    requested_status not in permitted_targets
                    or requested_status in NON_BLOCKING_APPOINTMENT_STATUSES
                ):
                    raise AppointmentTransitionError(
                        f"Status '{current_status}' cannot transition to '{requested_status}' while rescheduling."
                    )
                next_status = requested_status
            else:
                next_status = AppointmentStatus.RESCHEDULED.value
        elif requested_status is not None:
            if current_status in NON_BLOCKING_APPOINTMENT_STATUSES:
                raise AppointmentTransitionError(
                    f"Cannot update status of terminal '{current_status}' appointment."
                )
            if requested_status != current_status and requested_status not in permitted_targets:
                raise AppointmentTransitionError(
                    f"Cannot transition appointment status from '{current_status}' to '{requested_status}'."
                )
            next_status = requested_status
        else:
            next_status = current_status

        next_name = payload.customer_name if "customer_name" in fields_set else existing.customer_name
        next_phone = payload.customer_phone if "customer_phone" in fields_set else existing.customer_phone
        next_email = payload.customer_email if "customer_email" in fields_set else existing.customer_email
        next_service = payload.service if "service" in fields_set else existing.service

        if not next_phone and not next_email:
            raise AppointmentValidationError(
                "At least one of customer_phone or customer_email must remain set."
            )

        if has_schedule_fields:
            current_now = (
                _normalize_utc(now_utc, field_name="now_utc")
                if now_utc is not None
                else datetime.now(timezone.utc)
            )
            self._validate_slot_within_business_schedule(
                business=business,
                scheduled_at_utc=new_start_utc,
                duration_minutes=new_duration,
                now_utc=current_now,
            )
            await self._ensure_no_overlap(
                db,
                business_id=business_id,
                scheduled_at_utc=new_start_utc,
                duration_minutes=new_duration,
                exclude_appointment_id=existing.id,
            )

        credentials = self._get_calendar_credentials(business)
        next_google_event_id: Optional[str] = existing_google_event_id
        comp_action: Optional[str] = None
        old_summary, old_description = _build_calendar_event_details(
            customer_name=existing.customer_name,
            service=existing.service,
        )

        if credentials is not None:
            provider = self._resolve_calendar_provider()
            is_cancelling = (
                next_status == AppointmentStatus.CANCELLED.value
                and current_status != AppointmentStatus.CANCELLED.value
            )
            is_completing = (
                next_status == AppointmentStatus.COMPLETED.value
                and current_status != AppointmentStatus.COMPLETED.value
                and not has_schedule_fields
            )
            metadata_changed = (
                ("customer_name" in fields_set and next_name != existing.customer_name)
                or ("service" in fields_set and next_service != existing.service)
            )

            if is_cancelling and existing_google_event_id:
                try:
                    await provider.cancel_event(
                        credentials,
                        CalendarEventCancelRequest(
                            business_id=business_id,
                            calendar_id=credentials.calendar_id,
                            event_id=existing_google_event_id,
                        ),
                    )
                except CalendarProviderError as exc:
                    raise self._map_calendar_error(exc) from exc
            elif not is_completing and (
                has_schedule_fields or (metadata_changed and existing_google_event_id is not None)
            ):
                if has_schedule_fields:
                    await self._ensure_no_google_conflict(
                        business=business,
                        credentials=credentials,
                        scheduled_at_utc=new_start_utc,
                        duration_minutes=new_duration,
                        ignore_interval_utc=(
                            (old_start_utc, old_end_utc)
                            if existing_google_event_id is not None
                            else None
                        ),
                    )

                new_summary, new_description = _build_calendar_event_details(
                    customer_name=next_name,
                    service=next_service,
                )
                try:
                    if existing_google_event_id is not None:
                        await provider.update_event(
                            credentials,
                            CalendarEventUpdateRequest(
                                business_id=business_id,
                                calendar_id=credentials.calendar_id,
                                event_id=existing_google_event_id,
                                summary=new_summary,
                                description=new_description,
                                start_at=new_start_utc if has_schedule_fields else None,
                                end_at=(
                                    new_start_utc + timedelta(minutes=new_duration)
                                    if has_schedule_fields
                                    else None
                                ),
                                timezone=business_timezone if has_schedule_fields else None,
                            ),
                        )
                        comp_action = "restore"
                    elif has_schedule_fields:
                        created_ev = await provider.create_event(
                            credentials,
                            CalendarEventCreateRequest(
                                business_id=business_id,
                                calendar_id=credentials.calendar_id,
                                summary=new_summary,
                                description=new_description,
                                start_at=new_start_utc,
                                end_at=new_start_utc + timedelta(minutes=new_duration),
                                timezone=business_timezone,
                            ),
                        )
                        next_google_event_id = created_ev.event_id
                        comp_action = "delete"
                except CalendarProviderError as exc:
                    raise self._map_calendar_error(exc) from exc

        await self.appointment_repo.acquire_business_booking_lock(
            db,
            business_id=business_id,
        )
        notif_outbox_ids: List[uuid.UUID] = []
        try:
            locked = await self.appointment_repo.get_by_id(
                db,
                business_id=business_id,
                appointment_id=appointment_id,
                for_update=True,
            )
            if locked is None:
                raise AppointmentNotFoundError()
            prev_status = locked.status
            prev_start = (
                locked.scheduled_at.astimezone(timezone.utc)
                if locked.scheduled_at.tzinfo is not None
                else locked.scheduled_at.replace(tzinfo=timezone.utc)
            )
            prev_duration = locked.duration_minutes
            if has_schedule_fields:
                await self._ensure_no_overlap(
                    db,
                    business_id=business_id,
                    scheduled_at_utc=new_start_utc,
                    duration_minutes=new_duration,
                    exclude_appointment_id=locked.id,
                )
            updated = await self.appointment_repo.update_appointment(
                db,
                business_id=business_id,
                appointment_id=locked.id,
                customer_name=next_name,
                customer_phone=next_phone,
                customer_email=next_email,
                scheduled_at=new_start_utc,
                duration_minutes=new_duration,
                service=next_service,
                google_event_id=next_google_event_id,
                status=next_status,
            )
            if updated is None:
                await self._rollback_on_error(db)
                raise AppointmentNotFoundError()
            if _is_real_async_session(db):
                if (
                    next_status == AppointmentStatus.CANCELLED.value
                    and prev_status != AppointmentStatus.CANCELLED.value
                ):
                    notif_outbox_ids = await notification_service.record_event_in_tx(
                        db,
                        business_id=business_id,
                        event_type=NotificationEventType.BOOKING_CANCELLED.value,
                        severity="warning",
                        title="Appointment Cancelled",
                        message=(
                            f"Appointment for {updated.customer_name} "
                            f"({updated.scheduled_at.strftime('%Y-%m-%d %H:%M UTC')}) was cancelled."
                        ),
                        idempotency_key=f"booking_cancelled:{locked.id}",
                        link_url="/appointments",
                        resource_type="appointment",
                        resource_id=str(locked.id),
                    )
                elif (
                    new_start_utc != prev_start
                    or new_duration != prev_duration
                    or (
                        next_status == AppointmentStatus.RESCHEDULED.value
                        and prev_status != AppointmentStatus.RESCHEDULED.value
                    )
                ):
                    notif_outbox_ids = await notification_service.record_event_in_tx(
                        db,
                        business_id=business_id,
                        event_type=NotificationEventType.BOOKING_RESCHEDULED.value,
                        severity="info",
                        title="Appointment Rescheduled",
                        message=(
                            f"Appointment for {updated.customer_name} was moved to "
                            f"{updated.scheduled_at.strftime('%Y-%m-%d %H:%M UTC')}."
                        ),
                        idempotency_key=f"booking_rescheduled:{locked.id}:{updated.scheduled_at.isoformat()}:{updated.duration_minutes}",
                        link_url="/appointments",
                        resource_type="appointment",
                        resource_id=str(locked.id),
                    )
            updated = await self._commit_short_transaction(db, updated)
        except Exception as exc:
            await self._rollback_on_error(db)
            if credentials is not None and comp_action == "restore" and existing_google_event_id:
                await self._compensate_restore_google_event(
                    credentials=credentials,
                    event_id=existing_google_event_id,
                    summary=old_summary,
                    description=old_description,
                    start_at_utc=old_start_utc,
                    end_at_utc=old_end_utc,
                    timezone_name=business_timezone,
                )
            elif credentials is not None and comp_action == "delete" and next_google_event_id:
                await self._compensate_cancel_google_event(
                    credentials=credentials,
                    event_id=next_google_event_id,
                )
            if isinstance(exc, AppointmentOverlapError):
                raise AppointmentConflictError() from exc
            if isinstance(exc, IntegrityError) and AppointmentRepository._is_overlap_integrity_error(exc):
                raise AppointmentConflictError() from exc
            raise

        logger.info(
            f"Appointment updated: appointment_id={updated.id} business_id={business_id} "
            f"status={updated.status} scheduled_at={updated.scheduled_at.isoformat()}"
        )
        if notif_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                notif_outbox_ids,
                arq_pool=arq_pool,
            )
        return updated

    async def cancel_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        appointment_id: uuid.UUID,
        arq_pool: Optional[Any] = None,
    ) -> Appointment:
        """Cancels a tenant-owned pending/confirmed/rescheduled appointment, freeing its slot."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(appointment_id, field_name="appointment_id")

        business = await self._get_active_business(db, business_id=business_id)
        existing = await self.appointment_repo.get_by_id(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
            for_update=False,
        )
        if existing is None:
            raise AppointmentNotFoundError()

        permitted = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(existing.status, frozenset())
        if AppointmentStatus.CANCELLED.value not in permitted:
            raise AppointmentTransitionError(
                f"Cannot cancel an appointment in '{existing.status}' status."
            )

        credentials = self._get_calendar_credentials(business)
        if credentials is not None and existing.google_event_id:
            provider = self._resolve_calendar_provider()
            try:
                await provider.cancel_event(
                    credentials,
                    CalendarEventCancelRequest(
                        business_id=business_id,
                        calendar_id=credentials.calendar_id,
                        event_id=existing.google_event_id,
                    ),
                )
            except CalendarProviderError as exc:
                raise self._map_calendar_error(exc) from exc

        await self.appointment_repo.acquire_business_booking_lock(
            db,
            business_id=business_id,
        )
        notif_outbox_ids: List[uuid.UUID] = []
        try:
            locked = await self.appointment_repo.get_by_id(
                db,
                business_id=business_id,
                appointment_id=appointment_id,
                for_update=True,
            )
            if locked is None:
                await self._rollback_on_error(db)
                raise AppointmentNotFoundError()
            locked_permitted = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(
                locked.status, frozenset()
            )
            if AppointmentStatus.CANCELLED.value not in locked_permitted:
                await self._rollback_on_error(db)
                raise AppointmentTransitionError(
                    f"Cannot cancel an appointment in '{locked.status}' status."
                )
            updated = await self.appointment_repo.update_appointment(
                db,
                business_id=business_id,
                appointment_id=locked.id,
                status=AppointmentStatus.CANCELLED.value,
            )
            if updated is None:
                await self._rollback_on_error(db)
                raise AppointmentNotFoundError()
            if _is_real_async_session(db):
                notif_outbox_ids = await notification_service.record_event_in_tx(
                    db,
                    business_id=business_id,
                    event_type=NotificationEventType.BOOKING_CANCELLED.value,
                    severity="warning",
                    title="Appointment Cancelled",
                    message=(
                        f"Appointment for {updated.customer_name} "
                        f"({updated.scheduled_at.strftime('%Y-%m-%d %H:%M UTC')}) was cancelled."
                    ),
                    idempotency_key=f"booking_cancelled:{locked.id}",
                    link_url="/appointments",
                    resource_type="appointment",
                    resource_id=str(locked.id),
                )
            updated = await self._commit_short_transaction(db, updated)
        except (AppointmentNotFoundError, AppointmentTransitionError):
            raise
        except Exception:
            await self._rollback_on_error(db)
            raise

        logger.info(
            f"Appointment cancelled: appointment_id={updated.id} business_id={business_id}"
        )
        if notif_outbox_ids:
            await notification_service.enqueue_delivery_jobs(
                notif_outbox_ids,
                arq_pool=arq_pool,
            )
        return updated

    async def create_customer_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        customer_name: str,
        scheduled_at: datetime,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        service: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Appointment:
        """Creates a confirmed customer appointment bound to a verified business conversation."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(conversation_id, field_name="conversation_id")

        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise AppointmentOwnershipError(
                "Conversation does not belong to the authorized business."
            )

        norm_phone, norm_email = _normalize_customer_contacts(
            customer_phone=customer_phone,
            customer_email=customer_email,
            require_at_least_one=True,
        )
        clean_name = _sanitize_preserving_unicode(
            customer_name,
            field_name="customer_name",
            max_length=255,
        )
        if not clean_name:
            raise AppointmentValidationError("customer_name must contain a valid non-blank customer name.")
        clean_service = _sanitize_preserving_unicode(
            service,
            field_name="service",
            max_length=255,
        )
        normalized_duration = (
            _validate_positive_duration(duration_minutes)
            if duration_minutes is not None
            else None
        )
        normalized_scheduled = _normalize_utc(scheduled_at, field_name="scheduled_at")
        payload = AppointmentCreate.model_construct(
            customer_name=clean_name,
            customer_phone=norm_phone,
            customer_email=norm_email,
            scheduled_at=normalized_scheduled,
            duration_minutes=normalized_duration,
            service=clean_service,
            status=AppointmentStatus.CONFIRMED,
        )
        return await self.create_appointment(
            db,
            business_id=business_id,
            payload=payload,
            conversation_id=conversation_id,
            now_utc=now_utc,
        )

    async def reschedule_customer_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        appointment_id: uuid.UUID,
        new_scheduled_at: datetime,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ) -> Appointment:
        """Reschedules a confirmed appointment after verifying business, conversation, and contact ownership."""
        _validate_uuid_arg(business_id, field_name="business_id")
        existing = await self._verify_customer_ownership(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            appointment_id=appointment_id,
            customer_phone=customer_phone,
            customer_email=customer_email,
            for_update=False,
        )

        permitted_targets = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(
            existing.status, frozenset()
        )
        if AppointmentStatus.RESCHEDULED.value not in permitted_targets:
            raise AppointmentTransitionError(
                f"Cannot reschedule an appointment in '{existing.status}' status."
            )

        update_kwargs: dict[str, Any] = {
            "scheduled_at": _normalize_utc(new_scheduled_at, field_name="new_scheduled_at"),
        }
        if duration_minutes is not None:
            update_kwargs["duration_minutes"] = _validate_positive_duration(duration_minutes)

        return await self.update_appointment(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
            payload=AppointmentUpdate(**update_kwargs),
            now_utc=now_utc,
        )

    async def cancel_customer_appointment(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        appointment_id: uuid.UUID,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
    ) -> Appointment:
        """Cancels an appointment only after verifying business, conversation, and contact ownership."""
        await self._verify_customer_ownership(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            appointment_id=appointment_id,
            customer_phone=customer_phone,
            customer_email=customer_email,
            for_update=False,
        )
        return await self.cancel_appointment(
            db,
            business_id=business_id,
            appointment_id=appointment_id,
        )

    async def validate_customer_create_preconditions(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        customer_name: str,
        scheduled_at: datetime,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        service: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[Business, AppointmentCreate, int]:
        """Validates create inputs, conversation ownership, operating hours, and overlaps without persisting."""
        _validate_uuid_arg(business_id, field_name="business_id")
        _validate_uuid_arg(conversation_id, field_name="conversation_id")

        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise AppointmentOwnershipError(
                "Conversation does not belong to the authorized business."
            )

        business = await self._get_active_business(db, business_id=business_id)
        try:
            payload = AppointmentCreate(
                customer_name=customer_name,
                customer_phone=customer_phone,
                customer_email=customer_email,
                scheduled_at=scheduled_at,
                duration_minutes=duration_minutes,
                service=service,
                status=AppointmentStatus.CONFIRMED,
            )
        except ValueError as exc:
            raise AppointmentValidationError(str(exc)) from exc

        resolved_duration = (
            _validate_positive_duration(payload.duration_minutes)
            if payload.duration_minutes is not None
            else _validate_positive_duration(business.default_appointment_duration_minutes)
        )
        scheduled_utc = _normalize_utc(payload.scheduled_at)
        current_now = (
            _normalize_utc(now_utc, field_name="now_utc")
            if now_utc is not None
            else datetime.now(timezone.utc)
        )

        self._validate_slot_within_business_schedule(
            business=business,
            scheduled_at_utc=scheduled_utc,
            duration_minutes=resolved_duration,
            now_utc=current_now,
        )
        await self._ensure_no_overlap(
            db,
            business_id=business_id,
            scheduled_at_utc=scheduled_utc,
            duration_minutes=resolved_duration,
        )
        await self._ensure_no_google_conflict(
            business=business,
            credentials=self._get_calendar_credentials(business),
            scheduled_at_utc=scheduled_utc,
            duration_minutes=resolved_duration,
        )
        return business, payload, resolved_duration

    async def validate_customer_reschedule_preconditions(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        appointment_id: uuid.UUID,
        new_scheduled_at: datetime,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
        duration_minutes: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[Business, Appointment, datetime, int]:
        """Validates reschedule ownership, Option B status, operating hours, and overlaps without persisting."""
        existing = await self._verify_customer_ownership(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            appointment_id=appointment_id,
            customer_phone=customer_phone,
            customer_email=customer_email,
            for_update=False,
        )
        permitted = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(existing.status, frozenset())
        if AppointmentStatus.RESCHEDULED.value not in permitted:
            raise AppointmentTransitionError(
                f"Cannot reschedule an appointment in '{existing.status}' status."
            )

        business = await self._get_active_business(db, business_id=business_id)
        resolved_duration = (
            _validate_positive_duration(duration_minutes)
            if duration_minutes is not None
            else existing.duration_minutes
        )
        new_start_utc = _normalize_utc(new_scheduled_at, field_name="new_scheduled_at")
        current_now = (
            _normalize_utc(now_utc, field_name="now_utc")
            if now_utc is not None
            else datetime.now(timezone.utc)
        )

        self._validate_slot_within_business_schedule(
            business=business,
            scheduled_at_utc=new_start_utc,
            duration_minutes=resolved_duration,
            now_utc=current_now,
        )
        await self._ensure_no_overlap(
            db,
            business_id=business_id,
            scheduled_at_utc=new_start_utc,
            duration_minutes=resolved_duration,
            exclude_appointment_id=existing.id,
        )
        await self._ensure_no_google_conflict(
            business=business,
            credentials=self._get_calendar_credentials(business),
            scheduled_at_utc=new_start_utc,
            duration_minutes=resolved_duration,
            ignore_interval_utc=(
                (
                    existing.scheduled_at.astimezone(timezone.utc),
                    existing.scheduled_at.astimezone(timezone.utc)
                    + timedelta(minutes=existing.duration_minutes),
                )
                if existing.google_event_id is not None
                else None
            ),
        )
        return business, existing, new_start_utc, resolved_duration

    async def validate_customer_cancel_preconditions(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        appointment_id: uuid.UUID,
        customer_phone: Optional[str] = None,
        customer_email: Optional[str] = None,
    ) -> Tuple[Business, Appointment]:
        """Validates cancel ownership and Option B status eligibility without persisting."""
        existing = await self._verify_customer_ownership(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            appointment_id=appointment_id,
            customer_phone=customer_phone,
            customer_email=customer_email,
            for_update=False,
        )
        permitted = PERMITTED_APPOINTMENT_STATUS_TRANSITIONS.get(existing.status, frozenset())
        if AppointmentStatus.CANCELLED.value not in permitted:
            raise AppointmentTransitionError(
                f"Cannot cancel an appointment in '{existing.status}' status."
            )
        business = await self._get_active_business(db, business_id=business_id)
        return business, existing


appointment_service = AppointmentService()

__all__ = [
    "AppointmentCalendarSyncError",
    "AppointmentConflictError",
    "AppointmentNotFoundError",
    "AppointmentOutsideOperatingHoursError",
    "AppointmentOwnershipError",
    "AppointmentPastTimeError",
    "AppointmentService",
    "AppointmentServiceError",
    "AppointmentTransitionError",
    "AppointmentValidationError",
    "appointment_service",
]
