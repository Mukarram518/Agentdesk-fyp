"""Controlled local Appointment Booking tools with HMAC confirmation binding (Phase 9)."""

from dataclasses import asdict
from datetime import date as date_type, datetime, timezone
from typing import Any, Optional
import uuid
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.logging import logger
from app.orchestrator.schemas import AgentType
from app.services.appointment_service import (
    AppointmentCalendarSyncError,
    AppointmentConflictError,
    AppointmentNotFoundError,
    AppointmentOutsideOperatingHoursError,
    AppointmentOwnershipError,
    AppointmentPastTimeError,
    AppointmentService,
    AppointmentTransitionError,
    AppointmentValidationError,
    appointment_service as default_appointment_service,
)
from app.services.booking_confirmation import (
    BookingConfirmationUnavailableError,
    BookingProposalStore,
    PendingProposalSpec,
    ProposalResolutionResult,
    booking_proposal_store as default_booking_proposal_store,
)
from app.services.lead_scoring import (
    _has_meaningful_text,
    _sanitize_preserving_unicode,
    validate_contact,
)
from app.tools.base import BaseTool, ToolExecutionContext, ToolResult


def _validate_strict_bool(value: Any, *, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"Field '{field_name}' must be strictly boolean.")
    return value


def _validate_positive_optional_int(value: Any, *, field_name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"Field '{field_name}' must be a positive integer.")
    return value


def _format_local_datetime(dt: datetime, tz_name: str) -> tuple[str, str, str]:
    """Converts a datetime into (local_iso, weekday_name, human_label) in the business timezone."""
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    local_dt = aware.astimezone(ZoneInfo(tz_name))
    weekday_name = local_dt.strftime("%A")
    human_label = f"{local_dt.strftime('%A, %Y-%m-%d at %I:%M %p')} ({tz_name})"
    return local_dt.isoformat(), weekday_name, human_label


def _ensure_aware_datetime(value: datetime, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone offset or 'Z'.")
    return value


def _validate_customer_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("customer_name must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_name", max_length=255)
    if cleaned is None or not _has_meaningful_text(cleaned, min_word_chars=2):
        raise ValueError("customer_name must contain a valid non-blank customer name.")
    return cleaned


def _validate_optional_phone(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("customer_phone must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_phone", max_length=64)
    if cleaned is None:
        return None
    res = validate_contact(cleaned)
    if not res.is_valid or res.contact_type != "phone" or not res.normalized_contact:
        raise ValueError(res.reason or "customer_phone must be a valid phone number.")
    return res.normalized_contact


def _validate_optional_email(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("customer_email must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_email", max_length=255)
    if cleaned is None:
        return None
    res = validate_contact(cleaned)
    if not res.is_valid or res.contact_type != "email" or not res.normalized_contact:
        raise ValueError(res.reason or "customer_email must be a valid email address.")
    return res.normalized_contact


class CheckAppointmentAvailabilityArgs(BaseModel):
    """Strict schema for checking open booking slots on a calendar date."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    date: date_type = Field(
        ...,
        description="Calendar date in YYYY-MM-DD format within the business timezone.",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        description="Optional positive duration in minutes; defaults to the business setting.",
    )

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration_not_bool(cls, value: Any) -> Optional[int]:
        return _validate_positive_optional_int(value, field_name="duration_minutes")


class CreateAppointmentArgs(BaseModel):
    """Strict schema for proposing or confirming a local appointment."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    customer_name: str = Field(
        ...,
        max_length=255,
        description="Required customer full name.",
    )
    scheduled_at: datetime = Field(
        ...,
        description="Timezone-aware ISO-8601 start timestamp (with offset or 'Z').",
    )
    customer_phone: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Customer phone number (required if customer_email is omitted).",
    )
    customer_email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Customer email address (required if customer_phone is omitted).",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        description="Optional positive appointment duration in minutes.",
    )
    service: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Optional requested service or consultation topic.",
    )
    customer_confirmed: bool = Field(
        default=False,
        description="Set False when initially proposing details; set True only after explicit customer confirmation.",
    )

    @field_validator("customer_name", mode="before")
    @classmethod
    def validate_name(cls, value: Any) -> str:
        return _validate_customer_name(value)

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_phone(cls, value: Any) -> Optional[str]:
        return _validate_optional_phone(value)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_email(cls, value: Any) -> Optional[str]:
        return _validate_optional_email(value)

    @field_validator("service", mode="before")
    @classmethod
    def validate_service(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("service must be a string.")
        return _sanitize_preserving_unicode(value, field_name="service", max_length=255)

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration(cls, value: Any) -> Optional[int]:
        return _validate_positive_optional_int(value, field_name="duration_minutes")

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, field_name="scheduled_at")

    @field_validator("customer_confirmed", mode="before")
    @classmethod
    def validate_confirmed_bool(cls, value: Any) -> bool:
        return _validate_strict_bool(value, field_name="customer_confirmed")

    @model_validator(mode="after")
    def validate_requirements(self) -> "CreateAppointmentArgs":
        if not self.customer_phone and not self.customer_email:
            raise ValueError("At least one of customer_phone or customer_email is required.")
        return self


class RescheduleAppointmentArgs(BaseModel):
    """Strict schema for proposing or confirming rescheduling of a confirmed appointment."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    appointment_id: uuid.UUID = Field(
        ...,
        description="UUID of the confirmed appointment in the active conversation.",
    )
    new_scheduled_at: datetime = Field(
        ...,
        description="New timezone-aware ISO-8601 start timestamp (with offset or 'Z').",
    )
    customer_phone: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Customer-provided phone number for ownership verification.",
    )
    customer_email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Customer-provided email address for ownership verification.",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        description="Optional updated positive duration in minutes.",
    )
    customer_confirmed: bool = Field(
        default=False,
        description="Set False when initially proposing reschedule; set True only after explicit customer confirmation.",
    )

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_phone(cls, value: Any) -> Optional[str]:
        return _validate_optional_phone(value)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_email(cls, value: Any) -> Optional[str]:
        return _validate_optional_email(value)

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration(cls, value: Any) -> Optional[int]:
        return _validate_positive_optional_int(value, field_name="duration_minutes")

    @field_validator("new_scheduled_at")
    @classmethod
    def validate_new_scheduled_at(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, field_name="new_scheduled_at")

    @field_validator("customer_confirmed", mode="before")
    @classmethod
    def validate_confirmed_bool(cls, value: Any) -> bool:
        return _validate_strict_bool(value, field_name="customer_confirmed")

    @model_validator(mode="after")
    def validate_requirements(self) -> "RescheduleAppointmentArgs":
        if not self.customer_phone and not self.customer_email:
            raise ValueError("Customer phone or email is required to verify ownership.")
        return self


class CancelAppointmentArgs(BaseModel):
    """Strict schema for proposing or confirming cancellation of an active appointment."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    appointment_id: uuid.UUID = Field(
        ...,
        description="UUID of the active appointment in the current conversation.",
    )
    customer_phone: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Customer-provided phone number for ownership verification.",
    )
    customer_email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Customer-provided email address for ownership verification.",
    )
    customer_confirmed: bool = Field(
        default=False,
        description="Set False when initially proposing cancellation; set True only after explicit customer confirmation.",
    )

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_phone(cls, value: Any) -> Optional[str]:
        return _validate_optional_phone(value)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_email(cls, value: Any) -> Optional[str]:
        return _validate_optional_email(value)

    @field_validator("customer_confirmed", mode="before")
    @classmethod
    def validate_confirmed_bool(cls, value: Any) -> bool:
        return _validate_strict_bool(value, field_name="customer_confirmed")

    @model_validator(mode="after")
    def validate_requirements(self) -> "CancelAppointmentArgs":
        if not self.customer_phone and not self.customer_email:
            raise ValueError("Customer phone or email is required to verify ownership.")
        return self


def _booking_error_result(exc: Exception) -> ToolResult:
    """Maps domain exceptions to concise, non-leaking ToolResult failures."""
    if isinstance(exc, BookingConfirmationUnavailableError):
        return ToolResult(
            success=False,
            error=str(exc),
            error_code="CONFIRMATION_SERVICE_UNAVAILABLE",
        )
    if isinstance(exc, AppointmentCalendarSyncError):
        return ToolResult(
            success=False,
            error="Calendar service is temporarily unavailable. Please try again shortly.",
            error_code="CALENDAR_SYNC_UNAVAILABLE",
        )
    if isinstance(exc, AppointmentConflictError):
        return ToolResult(
            success=False,
            error="The requested appointment time overlaps an existing active booking.",
            error_code="SLOT_CONFLICT",
        )
    if isinstance(exc, AppointmentOutsideOperatingHoursError):
        return ToolResult(
            success=False,
            error=str(exc),
            error_code="OUTSIDE_OPERATING_HOURS",
        )
    if isinstance(exc, AppointmentPastTimeError):
        return ToolResult(
            success=False,
            error="Appointment time must be in the future.",
            error_code="PAST_APPOINTMENT_TIME",
        )
    if isinstance(exc, AppointmentTransitionError):
        return ToolResult(
            success=False,
            error=str(exc),
            error_code="TRANSITION_NOT_ALLOWED",
        )
    if isinstance(exc, AppointmentOwnershipError):
        return ToolResult(
            success=False,
            error="Appointment ownership could not be verified for this conversation and contact details.",
            error_code="OWNERSHIP_VERIFICATION_FAILED",
        )
    if isinstance(exc, AppointmentNotFoundError):
        return ToolResult(
            success=False,
            error="No matching appointment was found for this business.",
            error_code="APPOINTMENT_NOT_FOUND",
        )
    if isinstance(exc, AppointmentValidationError):
        return ToolResult(
            success=False,
            error=str(exc),
            error_code="APPOINTMENT_VALIDATION_ERROR",
        )
    logger.error(f"Unexpected booking tool failure: {type(exc).__name__}: {exc}", exc_info=True)
    return ToolResult(
        success=False,
        error="Unable to process the appointment request right now.",
        error_code="BOOKING_TOOL_ERROR",
    )


def _unauthorized_agent_result() -> ToolResult:
    return ToolResult(
        success=False,
        error="Booking tools are authorized only for the Booking Agent.",
        error_code="TOOL_UNAUTHORIZED",
    )


def _missing_conversation_result() -> ToolResult:
    return ToolResult(
        success=False,
        error="A verified conversation is required for appointment mutations.",
        error_code="CONVERSATION_REQUIRED",
    )


def _resolution_failure_result(resolution: ProposalResolutionResult) -> ToolResult:
    error_code_map = {
        "staged": "CUSTOMER_CONFIRMATION_REQUIRED",
        "mismatch_restaged": "CONFIRMATION_PROPOSAL_MISMATCH",
        "same_turn_blocked": "CUSTOMER_CONFIRMATION_REQUIRED",
        "confirmation_rejected": "CUSTOMER_CONFIRMATION_REJECTED",
        "conflicting_details": "CONFLICTING_CONFIRMATION_DETAILS",
        "confirmation_missing": "CUSTOMER_CONFIRMATION_REQUIRED",
    }
    staged_dict = asdict(resolution.staged_info) if resolution.staged_info is not None else None
    return ToolResult(
        success=False,
        data=(
            {
                "proposal_id": staged_dict["proposal_id"],
                "staged_proposal": staged_dict,
            }
            if staged_dict is not None
            else None
        ),
        error=resolution.reason,
        error_code=error_code_map.get(resolution.status, "CUSTOMER_CONFIRMATION_REQUIRED"),
        metadata={
            "proposal_staged": staged_dict is not None,
            "proposal_status": resolution.status,
            "staged_proposal": staged_dict,
        },
    )


async def _invalidate_on_precheck_failure(
    proposal_store: BookingProposalStore,
    *,
    business_id: uuid.UUID,
    conversation_id: uuid.UUID,
) -> None:
    try:
        await proposal_store.invalidate_proposal(
            business_id=business_id,
            conversation_id=conversation_id,
        )
    except BookingConfirmationUnavailableError:
        pass


class CheckAppointmentAvailabilityTool(BaseTool):
    """Read-only tool checking local appointment availability for a calendar date."""

    name = "check_appointment_availability"
    description = (
        "Check available appointment time slots for a specific date (YYYY-MM-DD) using "
        "the business timezone, operating hours, and active bookings."
    )
    args_schema = CheckAppointmentAvailabilityArgs

    def __init__(self, service: Optional[AppointmentService] = None) -> None:
        self.service = service or default_appointment_service

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.BOOKING:
            return _unauthorized_agent_result()

        validated = (
            args
            if isinstance(args, CheckAppointmentAvailabilityArgs)
            else CheckAppointmentAvailabilityArgs.model_validate(args)
        )

        try:
            availability = await self.service.get_availability(
                context.db,
                business_id=context.business_id,
                target_date=validated.date,
                duration_minutes=validated.duration_minutes,
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            return _booking_error_result(exc)

        tz = ZoneInfo(availability.timezone)
        weekday_name = availability.date.strftime("%A")
        formatted_date = f"{weekday_name}, {availability.date.isoformat()}"
        localized_slots = [
            (slot.start_at.astimezone(tz), slot.end_at.astimezone(tz))
            for slot in availability.slots
        ]
        serialized_slots = [
            {
                "start_at": start_local.isoformat(),
                "end_at": end_local.isoformat(),
            }
            for start_local, end_local in localized_slots
        ]

        if not availability.is_open:
            formatted = (
                f"Business is closed on {formatted_date} "
                f"({availability.timezone})."
            )
        elif not serialized_slots:
            formatted = (
                f"No available {availability.duration_minutes}-minute slots remain on "
                f"{formatted_date} ({availability.timezone})."
            )
        else:
            slot_labels = ", ".join(
                f"{start_local.strftime('%H:%M')}-{end_local.strftime('%H:%M')}"
                for start_local, end_local in localized_slots
            )
            formatted = (
                f"Available {availability.duration_minutes}-minute slots on "
                f"{formatted_date} ({availability.timezone}): {slot_labels}"
            )

        return ToolResult(
            success=True,
            data={
                "date": availability.date.isoformat(),
                "weekday": weekday_name,
                "formatted_date": formatted_date,
                "timezone": availability.timezone,
                "duration_minutes": availability.duration_minutes,
                "is_open": availability.is_open,
                "slots": serialized_slots,
            },
            formatted_text=formatted,
            metadata={
                "slot_count": len(serialized_slots),
                "is_open": availability.is_open,
                "weekday": weekday_name,
            },
        )


class CreateAppointmentTool(BaseTool):
    """Controlled tool staging or confirming a local appointment via HMAC confirmation binding."""

    name = "create_appointment"
    description = (
        "Stage or confirm a new appointment. Always check availability first. "
        "Pass customer_confirmed=false when proposing details to the customer; only pass "
        "customer_confirmed=true after the customer explicitly confirms the staged proposal."
    )
    args_schema = CreateAppointmentArgs

    def __init__(
        self,
        service: Optional[AppointmentService] = None,
        proposal_store: Optional[BookingProposalStore] = None,
    ) -> None:
        self.service = service or default_appointment_service
        self.proposal_store = proposal_store or default_booking_proposal_store

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.BOOKING:
            return _unauthorized_agent_result()
        if context.conversation_id is None:
            return _missing_conversation_result()

        validated = (
            args
            if isinstance(args, CreateAppointmentArgs)
            else CreateAppointmentArgs.model_validate(args)
        )

        try:
            business, clean_payload, resolved_duration = (
                await self.service.validate_customer_create_preconditions(
                    context.db,
                    business_id=context.business_id,
                    conversation_id=context.conversation_id,
                    customer_name=validated.customer_name,
                    scheduled_at=validated.scheduled_at,
                    customer_phone=validated.customer_phone,
                    customer_email=validated.customer_email,
                    duration_minutes=validated.duration_minutes,
                    service=validated.service,
                )
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentConflictError,
            AppointmentOutsideOperatingHoursError,
            AppointmentPastTimeError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            await _invalidate_on_precheck_failure(
                self.proposal_store,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
            )
            return _booking_error_result(exc)

        spec = PendingProposalSpec(
            business_id=context.business_id,
            conversation_id=context.conversation_id,
            action="create",
            timezone=business.timezone,
            customer_name=clean_payload.customer_name,
            customer_phone=clean_payload.customer_phone,
            customer_email=clean_payload.customer_email,
            scheduled_at_utc=clean_payload.scheduled_at,
            duration_minutes=resolved_duration,
            service=clean_payload.service,
        )

        try:
            resolution = await self.proposal_store.verify_and_consume_or_stage(
                db=context.db,
                spec=spec,
                current_turn_nonce=context.turn_nonce,
                latest_user_message=context.latest_user_message,
                llm_confirmed_flag=validated.customer_confirmed,
            )
        except BookingConfirmationUnavailableError as exc:
            return _booking_error_result(exc)

        if not resolution.authorized:
            return _resolution_failure_result(resolution)

        # Proposal consumed atomically; revalidate and persist (never restore proposal on failure)
        try:
            appointment = await self.service.create_customer_appointment(
                context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                customer_name=clean_payload.customer_name,
                scheduled_at=clean_payload.scheduled_at,
                customer_phone=clean_payload.customer_phone,
                customer_email=clean_payload.customer_email,
                duration_minutes=resolved_duration,
                service=clean_payload.service,
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentConflictError,
            AppointmentOutsideOperatingHoursError,
            AppointmentPastTimeError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            return _booking_error_result(exc)

        local_iso, weekday_name, human_label = _format_local_datetime(
            appointment.scheduled_at, business.timezone
        )
        return ToolResult(
            success=True,
            data={
                "appointment_id": str(appointment.id),
                "conversation_id": str(appointment.conversation_id)
                if appointment.conversation_id
                else None,
                "customer_name": appointment.customer_name,
                "scheduled_at": appointment.scheduled_at.isoformat(),
                "scheduled_at_local": local_iso,
                "weekday": weekday_name,
                "timezone": business.timezone,
                "duration_minutes": appointment.duration_minutes,
                "service": appointment.service,
                "status": appointment.status,
                "confirmation_verified_source": resolution.verified_message_source,
            },
            formatted_text=(
                f"Appointment confirmed: appointment_id={appointment.id}, "
                f"scheduled_at={human_label} [{local_iso}], "
                f"duration_minutes={appointment.duration_minutes}, status={appointment.status}."
            ),
            metadata={"appointment_id": str(appointment.id), "status": appointment.status},
        )


class RescheduleAppointmentTool(BaseTool):
    """Controlled tool staging or confirming rescheduling via HMAC confirmation binding."""

    name = "reschedule_appointment"
    description = (
        "Stage or confirm rescheduling of a confirmed appointment in this conversation after verifying "
        "customer phone/email ownership. Pass customer_confirmed=false when proposing; only pass "
        "customer_confirmed=true after the customer explicitly confirms the staged reschedule details."
    )
    args_schema = RescheduleAppointmentArgs

    def __init__(
        self,
        service: Optional[AppointmentService] = None,
        proposal_store: Optional[BookingProposalStore] = None,
    ) -> None:
        self.service = service or default_appointment_service
        self.proposal_store = proposal_store or default_booking_proposal_store

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.BOOKING:
            return _unauthorized_agent_result()
        if context.conversation_id is None:
            return _missing_conversation_result()

        validated = (
            args
            if isinstance(args, RescheduleAppointmentArgs)
            else RescheduleAppointmentArgs.model_validate(args)
        )

        try:
            business, existing, new_start_utc, resolved_duration = (
                await self.service.validate_customer_reschedule_preconditions(
                    context.db,
                    business_id=context.business_id,
                    conversation_id=context.conversation_id,
                    appointment_id=validated.appointment_id,
                    new_scheduled_at=validated.new_scheduled_at,
                    customer_phone=validated.customer_phone,
                    customer_email=validated.customer_email,
                    duration_minutes=validated.duration_minutes,
                )
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentConflictError,
            AppointmentOutsideOperatingHoursError,
            AppointmentPastTimeError,
            AppointmentTransitionError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            await _invalidate_on_precheck_failure(
                self.proposal_store,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
            )
            return _booking_error_result(exc)

        spec = PendingProposalSpec(
            business_id=context.business_id,
            conversation_id=context.conversation_id,
            action="reschedule",
            timezone=business.timezone,
            customer_name=existing.customer_name,
            customer_phone=validated.customer_phone,
            customer_email=validated.customer_email,
            scheduled_at_utc=new_start_utc,
            duration_minutes=resolved_duration,
            appointment_id=existing.id,
            existing_scheduled_at_utc=existing.scheduled_at,
            existing_duration_minutes=existing.duration_minutes,
            existing_service=existing.service,
            existing_status=existing.status,
            existing_updated_at_utc=existing.updated_at,
        )

        try:
            resolution = await self.proposal_store.verify_and_consume_or_stage(
                db=context.db,
                spec=spec,
                current_turn_nonce=context.turn_nonce,
                latest_user_message=context.latest_user_message,
                llm_confirmed_flag=validated.customer_confirmed,
            )
        except BookingConfirmationUnavailableError as exc:
            return _booking_error_result(exc)

        if not resolution.authorized:
            return _resolution_failure_result(resolution)

        try:
            updated = await self.service.reschedule_customer_appointment(
                context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                appointment_id=validated.appointment_id,
                new_scheduled_at=new_start_utc,
                customer_phone=validated.customer_phone,
                customer_email=validated.customer_email,
                duration_minutes=resolved_duration,
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentConflictError,
            AppointmentOutsideOperatingHoursError,
            AppointmentPastTimeError,
            AppointmentTransitionError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            return _booking_error_result(exc)

        local_iso, weekday_name, human_label = _format_local_datetime(
            updated.scheduled_at, business.timezone
        )
        return ToolResult(
            success=True,
            data={
                "appointment_id": str(updated.id),
                "conversation_id": str(updated.conversation_id)
                if updated.conversation_id
                else None,
                "scheduled_at": updated.scheduled_at.isoformat(),
                "scheduled_at_local": local_iso,
                "weekday": weekday_name,
                "timezone": business.timezone,
                "duration_minutes": updated.duration_minutes,
                "service": updated.service,
                "status": updated.status,
                "confirmation_verified_source": resolution.verified_message_source,
            },
            formatted_text=(
                f"Appointment rescheduled: appointment_id={updated.id}, "
                f"scheduled_at={human_label} [{local_iso}], "
                f"duration_minutes={updated.duration_minutes}, status={updated.status}."
            ),
            metadata={"appointment_id": str(updated.id), "status": updated.status},
        )


class CancelAppointmentTool(BaseTool):
    """Controlled tool staging or confirming cancellation via HMAC confirmation binding."""

    name = "cancel_appointment"
    description = (
        "Stage or confirm cancellation of an active appointment in this conversation after verifying "
        "customer phone/email ownership. Pass customer_confirmed=false when proposing; only pass "
        "customer_confirmed=true after the customer explicitly confirms cancelling the staged details."
    )
    args_schema = CancelAppointmentArgs

    def __init__(
        self,
        service: Optional[AppointmentService] = None,
        proposal_store: Optional[BookingProposalStore] = None,
    ) -> None:
        self.service = service or default_appointment_service
        self.proposal_store = proposal_store or default_booking_proposal_store

    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        if context.agent_type != AgentType.BOOKING:
            return _unauthorized_agent_result()
        if context.conversation_id is None:
            return _missing_conversation_result()

        validated = (
            args
            if isinstance(args, CancelAppointmentArgs)
            else CancelAppointmentArgs.model_validate(args)
        )

        try:
            business, existing = await self.service.validate_customer_cancel_preconditions(
                context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                appointment_id=validated.appointment_id,
                customer_phone=validated.customer_phone,
                customer_email=validated.customer_email,
            )
        except (
            AppointmentTransitionError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            await _invalidate_on_precheck_failure(
                self.proposal_store,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
            )
            return _booking_error_result(exc)

        spec = PendingProposalSpec(
            business_id=context.business_id,
            conversation_id=context.conversation_id,
            action="cancel",
            timezone=business.timezone,
            customer_name=existing.customer_name,
            customer_phone=validated.customer_phone,
            customer_email=validated.customer_email,
            appointment_id=existing.id,
            existing_scheduled_at_utc=existing.scheduled_at,
            existing_duration_minutes=existing.duration_minutes,
            existing_service=existing.service,
            existing_status=existing.status,
            existing_updated_at_utc=existing.updated_at,
        )

        try:
            resolution = await self.proposal_store.verify_and_consume_or_stage(
                db=context.db,
                spec=spec,
                current_turn_nonce=context.turn_nonce,
                latest_user_message=context.latest_user_message,
                llm_confirmed_flag=validated.customer_confirmed,
            )
        except BookingConfirmationUnavailableError as exc:
            return _booking_error_result(exc)

        if not resolution.authorized:
            return _resolution_failure_result(resolution)

        try:
            cancelled = await self.service.cancel_customer_appointment(
                context.db,
                business_id=context.business_id,
                conversation_id=context.conversation_id,
                appointment_id=validated.appointment_id,
                customer_phone=validated.customer_phone,
                customer_email=validated.customer_email,
            )
        except (
            AppointmentCalendarSyncError,
            AppointmentTransitionError,
            AppointmentOwnershipError,
            AppointmentNotFoundError,
            AppointmentValidationError,
        ) as exc:
            return _booking_error_result(exc)

        local_iso, weekday_name, human_label = _format_local_datetime(
            cancelled.scheduled_at, business.timezone
        )
        return ToolResult(
            success=True,
            data={
                "appointment_id": str(cancelled.id),
                "conversation_id": str(cancelled.conversation_id)
                if cancelled.conversation_id
                else None,
                "scheduled_at": cancelled.scheduled_at.isoformat(),
                "scheduled_at_local": local_iso,
                "weekday": weekday_name,
                "timezone": business.timezone,
                "duration_minutes": cancelled.duration_minutes,
                "status": cancelled.status,
                "confirmation_verified_source": resolution.verified_message_source,
            },
            formatted_text=(
                f"Appointment cancelled: appointment_id={cancelled.id}, "
                f"scheduled_at={human_label} [{local_iso}], status={cancelled.status}."
            ),
            metadata={"appointment_id": str(cancelled.id), "status": cancelled.status},
        )


__all__ = [
    "CancelAppointmentArgs",
    "CancelAppointmentTool",
    "CheckAppointmentAvailabilityArgs",
    "CheckAppointmentAvailabilityTool",
    "CreateAppointmentArgs",
    "CreateAppointmentTool",
    "RescheduleAppointmentArgs",
    "RescheduleAppointmentTool",
]
