"""Pydantic schemas for tenant-scoped appointments and availability (Phase 9)."""

from datetime import date, datetime, timezone
from enum import Enum
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.appointment import AppointmentStatus, VALID_APPOINTMENT_STATUSES
from app.schemas.lead import SortOrder, VALID_SORT_ORDERS
from app.services.lead_scoring import (
    _has_meaningful_text,
    _sanitize_preserving_unicode,
    validate_contact,
)


class AppointmentSortField(str, Enum):
    """Allowlisted columns supported for appointment sorting."""

    SCHEDULED_AT = "scheduled_at"
    CREATED_AT = "created_at"


VALID_APPOINTMENT_SORT_FIELDS = frozenset(item.value for item in AppointmentSortField)
ALLOWED_CREATE_APPOINTMENT_STATUSES = frozenset(
    {
        AppointmentStatus.PENDING.value,
        AppointmentStatus.CONFIRMED.value,
    }
)


def _validate_customer_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("customer_name must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_name", max_length=255)
    if cleaned is None or not _has_meaningful_text(cleaned, min_word_chars=2):
        raise ValueError("customer_name must contain a valid non-blank customer name.")
    return cleaned


def _validate_optional_phone(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("customer_phone must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_phone", max_length=64)
    if cleaned is None:
        return None
    result = validate_contact(cleaned)
    if not result.is_valid or result.contact_type != "phone" or not result.normalized_contact:
        raise ValueError(result.reason or "customer_phone must be a valid phone number.")
    return result.normalized_contact


def _validate_optional_email(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("customer_email must be a string.")
    cleaned = _sanitize_preserving_unicode(value, field_name="customer_email", max_length=255)
    if cleaned is None:
        return None
    result = validate_contact(cleaned)
    if not result.is_valid or result.contact_type != "email" or not result.normalized_contact:
        raise ValueError(result.reason or "customer_email must be a valid email address.")
    return result.normalized_contact


def _validate_optional_service(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("service must be a string.")
    return _sanitize_preserving_unicode(value, field_name="service", max_length=255)


def _reject_bool_for_int(value: object, *, field_name: str) -> object:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a positive integer.")
    return value


def _ensure_aware_datetime(value: datetime, *, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone offset or 'Z'.")
    return value


def _normalize_filter_datetime(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class AppointmentCreate(BaseModel):
    """Strict input schema for creating a local appointment."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    customer_name: str = Field(
        ...,
        max_length=255,
        description="Required customer full or display name.",
    )
    customer_phone: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Optional customer phone number (required if customer_email is omitted).",
    )
    customer_email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Optional customer email address (required if customer_phone is omitted).",
    )
    scheduled_at: datetime = Field(
        ...,
        description="Timezone-aware appointment start timestamp.",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        description="Optional positive appointment duration in minutes (defaults to business configuration).",
    )
    service: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Optional requested service or consultation label.",
    )
    status: AppointmentStatus = Field(
        default=AppointmentStatus.CONFIRMED,
        description="Initial appointment status ('confirmed' or 'pending').",
    )

    @field_validator("customer_name", mode="before")
    @classmethod
    def validate_customer_name(cls, value: object) -> str:
        return _validate_customer_name(value)

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_customer_phone(cls, value: object) -> Optional[str]:
        return _validate_optional_phone(value)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_customer_email(cls, value: object) -> Optional[str]:
        return _validate_optional_email(value)

    @field_validator("service", mode="before")
    @classmethod
    def validate_service(cls, value: object) -> Optional[str]:
        return _validate_optional_service(value)

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration_not_bool(cls, value: object) -> object:
        if value is None:
            return None
        return _reject_bool_for_int(value, field_name="duration_minutes")

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at_aware(cls, value: datetime) -> datetime:
        return _ensure_aware_datetime(value, field_name="scheduled_at")

    @field_validator("status", mode="before")
    @classmethod
    def validate_initial_status(cls, value: object) -> str:
        raw = value.value if isinstance(value, AppointmentStatus) else value
        if not isinstance(raw, str) or raw.strip() not in ALLOWED_CREATE_APPOINTMENT_STATUSES:
            raise ValueError(
                f"Initial appointment status must be one of {sorted(ALLOWED_CREATE_APPOINTMENT_STATUSES)}."
            )
        return raw.strip()

    @model_validator(mode="after")
    def validate_contact_present(self) -> "AppointmentCreate":
        if not self.customer_phone and not self.customer_email:
            raise ValueError("At least one of customer_phone or customer_email is required.")
        return self


class AppointmentUpdate(BaseModel):
    """Strict input schema for owner appointment updates, rescheduling, and lifecycle transitions."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    customer_name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated customer name.",
    )
    customer_phone: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Updated customer phone number.",
    )
    customer_email: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated customer email address.",
    )
    scheduled_at: Optional[datetime] = Field(
        default=None,
        description="Updated timezone-aware appointment start timestamp.",
    )
    duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        description="Updated positive appointment duration in minutes.",
    )
    service: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated service or consultation label.",
    )
    status: Optional[AppointmentStatus] = Field(
        default=None,
        description="Target lowercase lifecycle status.",
    )

    @field_validator("customer_name", mode="before")
    @classmethod
    def validate_customer_name(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        return _validate_customer_name(value)

    @field_validator("customer_phone", mode="before")
    @classmethod
    def validate_customer_phone(cls, value: object) -> Optional[str]:
        return _validate_optional_phone(value)

    @field_validator("customer_email", mode="before")
    @classmethod
    def validate_customer_email(cls, value: object) -> Optional[str]:
        return _validate_optional_email(value)

    @field_validator("service", mode="before")
    @classmethod
    def validate_service(cls, value: object) -> Optional[str]:
        return _validate_optional_service(value)

    @field_validator("duration_minutes", mode="before")
    @classmethod
    def validate_duration_not_bool(cls, value: object) -> object:
        if value is None:
            return None
        return _reject_bool_for_int(value, field_name="duration_minutes")

    @field_validator("scheduled_at")
    @classmethod
    def validate_scheduled_at_aware(cls, value: Optional[datetime]) -> Optional[datetime]:
        if value is None:
            return None
        return _ensure_aware_datetime(value, field_name="scheduled_at")

    @field_validator("status", mode="before")
    @classmethod
    def validate_status_value(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        raw = value.value if isinstance(value, AppointmentStatus) else value
        if not isinstance(raw, str) or raw.strip() not in VALID_APPOINTMENT_STATUSES:
            raise ValueError(
                f"Invalid appointment status. Allowed values: {sorted(VALID_APPOINTMENT_STATUSES)}."
            )
        return raw.strip()

    @model_validator(mode="after")
    def validate_non_empty_and_non_nullable_fields(self) -> "AppointmentUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one appointment field must be provided for update.")
        for required_field in ("customer_name", "scheduled_at", "duration_minutes", "status"):
            if required_field in self.model_fields_set and getattr(self, required_field) is None:
                raise ValueError(f"{required_field} cannot be null.")
        if (
            "customer_phone" in self.model_fields_set
            and "customer_email" in self.model_fields_set
            and self.customer_phone is None
            and self.customer_email is None
        ):
            raise ValueError("At least one of customer_phone or customer_email must remain set.")
        return self


class AppointmentCancelRequest(BaseModel):
    """Strict optional empty body for appointment cancellation."""

    model_config = ConfigDict(extra="forbid")


class AppointmentFilterParams(BaseModel):
    """Validated query parameters for tenant-scoped appointment listing."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    status: Optional[AppointmentStatus] = Field(
        default=None,
        description="Optional filter by exact lowercase appointment status.",
    )
    date_from: Optional[datetime] = Field(
        default=None,
        description="Optional inclusive lower bound for scheduled_at.",
    )
    date_to: Optional[datetime] = Field(
        default=None,
        description="Optional inclusive upper bound for scheduled_at.",
    )
    sort: AppointmentSortField = Field(
        default=AppointmentSortField.SCHEDULED_AT,
        description="Allowlisted sort column ('scheduled_at' or 'created_at').",
    )
    order: SortOrder = Field(
        default=SortOrder.ASC,
        description="Sort direction ('asc' or 'desc').",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum appointments per page (1-200).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Pagination offset (>= 0).",
    )

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, value: object) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, AppointmentStatus):
            return value.value
        if not isinstance(value, str) or value.strip() not in VALID_APPOINTMENT_STATUSES:
            raise ValueError(
                f"Invalid appointment status. Allowed values: {sorted(VALID_APPOINTMENT_STATUSES)}."
            )
        return value.strip()

    @field_validator("sort", mode="before")
    @classmethod
    def validate_sort(cls, value: object) -> str:
        if isinstance(value, AppointmentSortField):
            return value.value
        if not isinstance(value, str) or value.strip() not in VALID_APPOINTMENT_SORT_FIELDS:
            raise ValueError(
                f"Invalid sort field. Allowed values: {sorted(VALID_APPOINTMENT_SORT_FIELDS)}."
            )
        return value.strip()

    @field_validator("order", mode="before")
    @classmethod
    def validate_order(cls, value: object) -> str:
        if isinstance(value, SortOrder):
            return value.value
        if not isinstance(value, str) or value.strip() not in VALID_SORT_ORDERS:
            raise ValueError(
                f"Invalid sort order. Allowed values: {sorted(VALID_SORT_ORDERS)}."
            )
        return value.strip()

    @model_validator(mode="after")
    def validate_date_range(self) -> "AppointmentFilterParams":
        normalized_from = _normalize_filter_datetime(self.date_from)
        normalized_to = _normalize_filter_datetime(self.date_to)
        object.__setattr__(self, "date_from", normalized_from)
        object.__setattr__(self, "date_to", normalized_to)
        if normalized_from is not None and normalized_to is not None:
            if normalized_from > normalized_to:
                raise ValueError("date_from must be less than or equal to date_to.")
        return self


class AvailabilitySlot(BaseModel):
    """Single available local booking slot within business operating hours."""

    model_config = ConfigDict(extra="forbid")

    start_at: datetime
    end_at: datetime


class AppointmentAvailabilityResponse(BaseModel):
    """Computed availability response for a single local calendar date."""

    model_config = ConfigDict(extra="forbid")

    date: date
    timezone: str
    duration_minutes: int
    is_open: bool
    slots: List[AvailabilitySlot] = Field(default_factory=list)


class AppointmentResponse(BaseModel):
    """Serialized Appointment representation returned by repository/service/API layers."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    id: uuid.UUID
    business_id: uuid.UUID
    conversation_id: Optional[uuid.UUID] = None
    customer_name: str
    customer_phone: Optional[str] = None
    customer_email: Optional[str] = None
    scheduled_at: datetime
    duration_minutes: int
    service: Optional[str] = None
    google_event_id: Optional[str] = None
    status: AppointmentStatus
    created_at: datetime
    updated_at: datetime


class AppointmentListResponse(BaseModel):
    """Paginated response wrapper for tenant-scoped appointment listings."""

    model_config = ConfigDict(extra="forbid")

    items: List[AppointmentResponse]
    total: int
    limit: int
    offset: int


__all__ = [
    "ALLOWED_CREATE_APPOINTMENT_STATUSES",
    "AppointmentAvailabilityResponse",
    "AppointmentCancelRequest",
    "AppointmentCreate",
    "AppointmentFilterParams",
    "AppointmentListResponse",
    "AppointmentResponse",
    "AppointmentSortField",
    "AppointmentStatus",
    "AppointmentUpdate",
    "AvailabilitySlot",
    "SortOrder",
    "VALID_APPOINTMENT_SORT_FIELDS",
    "VALID_APPOINTMENT_STATUSES",
]
