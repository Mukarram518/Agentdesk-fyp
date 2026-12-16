"""Pydantic schemas for business entities and onboarding."""

from datetime import datetime
import uuid
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.validators import (
    MAX_APPOINTMENT_DURATION_MINUTES,
    normalize_email_or_raise,
    validate_and_normalize_slug,
)
from app.core.widget_auth import validate_allowed_origins
from app.models.business import (
    validate_business_timezone,
    validate_operating_hours,
)


class BusinessCreate(BaseModel):
    """Payload for creating a new business during onboarding."""

    name: str = Field(
        ...,
        min_length=2,
        max_length=255,
        description="Business display name",
        examples=["Acme Dental Care"],
    )
    slug: Optional[str] = Field(
        None,
        min_length=2,
        max_length=100,
        description="Optional custom URL-friendly identifier",
        examples=["acme-dental-care"],
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Trims whitespace and ensures name is not empty."""
        if not v or not v.strip():
            raise ValueError("Business name cannot be empty.")
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Business name must be at least 2 characters.")
        if len(cleaned) > 255:
            raise ValueError("Business name cannot exceed 255 characters.")
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: Optional[str]) -> Optional[str]:
        """Normalizes and validates user-supplied slug if provided."""
        return validate_and_normalize_slug(v)


# Backward-compatible alias matching project request conventions
BusinessCreateRequest = BusinessCreate


class BusinessResponse(BaseModel):
    """Public business representation returned to authenticated users."""

    id: uuid.UUID
    name: str
    slug: str
    is_active: bool = True
    role: Optional[str] = Field(
        None,
        description="The authenticated user's role in this business ('owner', 'admin', 'member')",
    )
    notification_email: Optional[str] = Field(
        default=None,
        description="Optional owner-configured notification recipient email (returned to business owners).",
    )
    notification_email_verified: bool = Field(
        default=False,
        description="Whether a configured alternative notification_email has been verified.",
    )
    timezone: Optional[str] = Field(
        default=None,
        description="Canonical IANA timezone identifier for the business.",
    )
    default_appointment_duration_minutes: Optional[int] = Field(
        default=None,
        description="Default appointment slot duration in minutes.",
    )
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
        "populate_by_name": True,
    }

    @classmethod
    def from_orm_business(
        cls, business, role: Optional[str] = None
    ) -> "BusinessResponse":
        """Factory method constructing BusinessResponse from an ORM Business model."""
        is_owner = role == "owner"
        return cls(
            id=business.id,
            name=business.name,
            slug=business.slug,
            is_active=business.is_active,
            role=role,
            notification_email=(
                getattr(business, "notification_email", None) if is_owner else None
            ),
            notification_email_verified=(
                bool(getattr(business, "notification_email_verified", False))
                if is_owner
                else False
            ),
            timezone=getattr(business, "timezone", None),
            default_appointment_duration_minutes=getattr(
                business, "default_appointment_duration_minutes", None
            ),
            created_at=business.created_at,
            updated_at=business.updated_at,
        )


def _normalize_optional_notification_email(value: object) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Notification email must be a string or null.")
    cleaned = value.strip()
    if not cleaned:
        return None
    return normalize_email_or_raise(cleaned, field_name="Notification email")


class BusinessUpdate(BaseModel):
    """Owner payload for PATCH /api/v1/businesses/current."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(
        default=None,
        min_length=2,
        max_length=255,
        description="Updated business display name.",
    )
    notification_email: Optional[str] = Field(
        default=None,
        max_length=254,
        description="Separately configurable notification recipient email (null clears back to owner login email).",
    )
    timezone: Optional[str] = Field(
        default=None,
        description="Canonical IANA timezone identifier.",
    )
    default_appointment_duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        le=MAX_APPOINTMENT_DURATION_MINUTES,
        description="Default positive appointment duration in minutes (1-1440).",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Business name must be at least 2 characters.")
        if len(cleaned) > 255:
            raise ValueError("Business name cannot exceed 255 characters.")
        return cleaned

    @field_validator("notification_email", mode="before")
    @classmethod
    def validate_notification_email(cls, v: object) -> Optional[str]:
        return _normalize_optional_notification_email(v)

    @field_validator("timezone")
    @classmethod
    def validate_timezone_value(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return validate_business_timezone(v)

    @field_validator("default_appointment_duration_minutes", mode="before")
    @classmethod
    def reject_bool_duration(cls, v: object) -> object:
        if v is None:
            return None
        if isinstance(v, bool):
            raise ValueError("default_appointment_duration_minutes must be a positive integer.")
        return v

    @model_validator(mode="after")
    def validate_non_empty_update(self) -> "BusinessUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one business setting must be provided.")
        for required_field in ("name", "timezone", "default_appointment_duration_minutes"):
            if required_field in self.model_fields_set and getattr(self, required_field) is None:
                raise ValueError(f"{required_field} cannot be null.")
        return self


class BusinessNotificationEmailUpdate(BaseModel):
    """Owner payload for setting or clearing the business notification recipient email."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    notification_email: Optional[str] = Field(
        ...,
        max_length=254,
        description="Alternative notification email, or null/empty to use owner's login email.",
    )

    @field_validator("notification_email", mode="before")
    @classmethod
    def validate_notification_email(cls, v: object) -> Optional[str]:
        return _normalize_optional_notification_email(v)


class BusinessNotificationEmailVerifyRequest(BaseModel):
    """Owner payload for confirming verification of an alternative notification email."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    token: str = Field(
        ...,
        min_length=16,
        max_length=256,
        description="Verification token/code sent to the configured alternative notification email.",
    )

    @field_validator("token")
    @classmethod
    def validate_token(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 16 or any(ch.isspace() for ch in cleaned):
            raise ValueError("Verification token format is invalid.")
        return cleaned


class BusinessNotificationSettingsResponse(BaseModel):
    """Owner-facing safe summary of independent notification, login, and calendar emails."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    notification_email: Optional[str] = None
    notification_email_verified: bool = False
    notification_email_verified_at: Optional[datetime] = None
    suggested_login_email: Optional[str] = None
    effective_recipient_email: Optional[str] = None
    delivery_enabled: bool = True
    verification_required: bool = False
    pending_verification: bool = False
    google_calendar_account_email: Optional[str] = None
    updated_at: datetime


class BusinessNotificationEmailVerificationSendResponse(BaseModel):
    """Response returned after dispatching an alternative notification email verification link/code."""

    model_config = ConfigDict(extra="forbid")

    sent: bool
    recipient_email: str
    expires_in_minutes: int
    message: str


class BusinessWidgetSettingsResponse(BaseModel):
    """Owner-facing representation of a business's public widget identity and allowed origins."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    business_id: uuid.UUID = Field(..., description="Authorized business tenant UUID.")
    public_widget_id: uuid.UUID = Field(
        ...,
        description="Non-secret public identifier used to locate the business widget.",
    )
    widget_token_version: int = Field(
        ...,
        ge=1,
        description="Monotonic token version incremented whenever public_widget_id is rotated.",
    )
    allowed_origins: List[str] = Field(
        default_factory=list,
        description="Normalized allowlist of origins permitted to load the public widget.",
    )
    updated_at: datetime = Field(..., description="Timestamp of last business settings update.")

    @classmethod
    def from_orm_business(cls, business) -> "BusinessWidgetSettingsResponse":
        """Constructs BusinessWidgetSettingsResponse from an ORM Business model."""
        return cls(
            business_id=business.id,
            public_widget_id=business.public_widget_id,
            widget_token_version=business.widget_token_version,
            allowed_origins=list(business.allowed_origins or []),
            updated_at=business.updated_at,
        )


class BusinessWidgetOriginsUpdate(BaseModel):
    """Payload for updating a business's allowed_origins list."""

    model_config = ConfigDict(extra="forbid")

    allowed_origins: List[str] = Field(
        ...,
        description="List of normalized HTTP/HTTPS origins (empty list denies all public widget access).",
    )

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins_list(cls, v: List[str]) -> List[str]:
        """Validates, normalizes, deduplicates, and caps allowed_origins."""
        return validate_allowed_origins(v)


class BusinessWidgetRotateRequest(BaseModel):
    """Strict optional empty body for public widget ID rotation (rejects client-injected fields)."""

    model_config = ConfigDict(extra="forbid")


class BusinessWidgetRotateResponse(BaseModel):
    """Response returned after rotating a business's public widget identifier."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    business_id: uuid.UUID = Field(..., description="Authorized business tenant UUID.")
    public_widget_id: uuid.UUID = Field(
        ...,
        description="Newly generated non-secret public widget identifier.",
    )
    widget_token_version: int = Field(
        ...,
        ge=1,
        description="Incremented token version invalidating prior public widget tokens.",
    )
    updated_at: datetime = Field(..., description="Timestamp of rotation.")

    @classmethod
    def from_orm_business(cls, business) -> "BusinessWidgetRotateResponse":
        """Constructs BusinessWidgetRotateResponse from an ORM Business model."""
        return cls(
            business_id=business.id,
            public_widget_id=business.public_widget_id,
            widget_token_version=business.widget_token_version,
            updated_at=business.updated_at,
        )


class BusinessOperatingHoursInterval(BaseModel):
    """Single HH:MM-bounded open interval within a business weekday schedule."""

    model_config = ConfigDict(extra="forbid")

    open: str
    close: str


class BusinessWeekdaySchedule(BaseModel):
    """Structured operating-hours entry for one weekday."""

    model_config = ConfigDict(extra="forbid")

    is_open: bool
    intervals: List[BusinessOperatingHoursInterval] = Field(default_factory=list)


class BusinessBookingSettingsResponse(BaseModel):
    """Owner-facing representation of a business's booking timezone, operating hours, and duration."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    business_id: uuid.UUID = Field(..., description="Authorized business tenant UUID.")
    timezone: str = Field(..., description="Canonical IANA timezone name.")
    operating_hours: Dict[str, BusinessWeekdaySchedule] = Field(
        ...,
        description="Structured weekday operating hours mapping.",
    )
    default_appointment_duration_minutes: int = Field(
        ...,
        gt=0,
        description="Default appointment slot duration in minutes.",
    )
    updated_at: datetime = Field(..., description="Timestamp of last business settings update.")

    @classmethod
    def from_orm_business(cls, business) -> "BusinessBookingSettingsResponse":
        """Constructs BusinessBookingSettingsResponse from an ORM Business model."""
        return cls(
            business_id=business.id,
            timezone=business.timezone,
            operating_hours=business.operating_hours,
            default_appointment_duration_minutes=business.default_appointment_duration_minutes,
            updated_at=business.updated_at,
        )


class BusinessBookingSettingsUpdate(BaseModel):
    """Strict partial update payload for owner business booking configuration."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    timezone: Optional[str] = Field(
        default=None,
        description="Canonical IANA timezone identifier (e.g. 'Asia/Karachi').",
    )
    operating_hours: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Full 7-weekday operating_hours object.",
    )
    default_appointment_duration_minutes: Optional[int] = Field(
        default=None,
        gt=0,
        le=MAX_APPOINTMENT_DURATION_MINUTES,
        description="Default positive appointment duration in minutes (1-1440).",
    )

    @field_validator("timezone")
    @classmethod
    def validate_timezone_value(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_business_timezone(value)

    @field_validator("operating_hours")
    @classmethod
    def validate_operating_hours_value(
        cls, value: Optional[Dict[str, Any]]
    ) -> Optional[Dict[str, Dict[str, Any]]]:
        if value is None:
            return None
        return validate_operating_hours(value)

    @field_validator("default_appointment_duration_minutes", mode="before")
    @classmethod
    def reject_bool_duration(cls, value: object) -> object:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("default_appointment_duration_minutes must be a positive integer.")
        return value

    @model_validator(mode="after")
    def validate_non_empty_update(self) -> "BusinessBookingSettingsUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one booking setting must be provided.")
        for field_name in ("timezone", "operating_hours", "default_appointment_duration_minutes"):
            if field_name in self.model_fields_set and getattr(self, field_name) is None:
                raise ValueError(f"{field_name} cannot be null.")
        return self
