"""Pydantic schemas for Phase 17 Stage 2 in-app notifications and channel/event preferences."""

from datetime import datetime
from typing import Dict, List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.validators import normalize_pakistani_phone_or_raise
from app.models.notification import (
    NotificationEventType,
    NotificationSeverity,
    VALID_NOTIFICATION_EVENT_TYPES,
    default_notification_event_preferences,
)


class NotificationResponse(BaseModel):
    """Sanitized tenant-scoped in-app notification response."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    event_type: NotificationEventType
    severity: NotificationSeverity
    title: str
    message: str
    link_url: Optional[str] = None
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    is_read: bool
    read_at: Optional[datetime] = None
    created_at: datetime


class NotificationListResponse(BaseModel):
    """Paginated notification list with authoritative server unread count."""

    model_config = ConfigDict(extra="forbid")

    items: List[NotificationResponse]
    total: int
    unread_count: int
    limit: int
    offset: int


class NotificationUnreadCountResponse(BaseModel):
    """Lightweight unread notification count payload for dashboard header polling."""

    model_config = ConfigDict(extra="forbid")

    unread_count: int = Field(..., ge=0)


class NotificationMarkAllReadResponse(BaseModel):
    """Result returned after marking all business unread notifications as read."""

    model_config = ConfigDict(extra="forbid")

    updated_count: int = Field(..., ge=0)
    unread_count: int = Field(default=0, ge=0)


class NotificationPreferencesResponse(BaseModel):
    """Owner-facing summary of notification channels, event toggles, and readiness (zero secrets)."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    in_app_enabled: bool
    email_enabled: bool
    sms_enabled: bool
    sms_phone_number: Optional[str] = None
    events: Dict[str, bool] = Field(default_factory=default_notification_event_preferences)
    notification_email: Optional[str] = None
    notification_email_verified: bool = False
    suggested_login_email: Optional[str] = None
    effective_email_recipient: Optional[str] = None
    email_delivery_ready: bool = True
    google_calendar_account_email: Optional[str] = None
    sms_provider: str = "console"
    sms_delivery_ready: bool = False
    updated_at: datetime


class NotificationPreferencesUpdate(BaseModel):
    """Strict partial update payload for business notification channels and event toggles."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    in_app_enabled: Optional[bool] = None
    email_enabled: Optional[bool] = None
    sms_enabled: Optional[bool] = None
    sms_phone_number: Optional[str] = Field(
        default=None,
        max_length=32,
        description="Pakistani mobile number in +923XXXXXXXXX format (empty/null clears it).",
    )
    events: Optional[Dict[str, bool]] = Field(
        default=None,
        description="Partial or full map of event types to boolean enablement.",
    )

    @field_validator("in_app_enabled", "email_enabled", "sms_enabled", mode="before")
    @classmethod
    def validate_strict_bool(cls, v: object) -> Optional[bool]:
        if v is None:
            return None
        if not isinstance(v, bool):
            raise ValueError("Preference flags must be boolean values.")
        return v

    @field_validator("sms_phone_number", mode="before")
    @classmethod
    def validate_sms_phone_number(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("SMS phone number must be a string or null.")
        cleaned = v.strip()
        if not cleaned:
            return None
        return normalize_pakistani_phone_or_raise(cleaned, field_name="SMS phone number")

    @field_validator("events")
    @classmethod
    def validate_events_map(cls, v: Optional[Dict[str, bool]]) -> Optional[Dict[str, bool]]:
        if v is None:
            return None
        if not isinstance(v, dict):
            raise ValueError("events must be an object mapping event types to booleans.")
        cleaned: Dict[str, bool] = {}
        for key, val in v.items():
            if not isinstance(key, str) or key.strip() not in VALID_NOTIFICATION_EVENT_TYPES:
                raise ValueError(
                    f"Unsupported notification event '{key}'. "
                    f"Allowed: {sorted(VALID_NOTIFICATION_EVENT_TYPES)}."
                )
            if not isinstance(val, bool):
                raise ValueError(f"Preference for event '{key}' must be a boolean.")
            cleaned[key.strip()] = val
        return cleaned

    @model_validator(mode="after")
    def validate_non_empty(self) -> "NotificationPreferencesUpdate":
        if not self.model_fields_set:
            raise ValueError("At least one notification preference must be provided.")
        for bool_field in ("in_app_enabled", "email_enabled", "sms_enabled"):
            if bool_field in self.model_fields_set and getattr(self, bool_field) is None:
                raise ValueError(f"{bool_field} cannot be null.")
        if "events" in self.model_fields_set and self.events is None:
            raise ValueError("events cannot be null.")
        return self
