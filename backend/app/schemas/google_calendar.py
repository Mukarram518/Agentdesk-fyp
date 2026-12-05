"""Pydantic schemas for Google Calendar OAuth and integration endpoints (Phase 10 Step 4)."""

from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class GoogleCalendarConnectResponse(BaseModel):
    """Safe response containing the Google Calendar OAuth authorization URL."""

    model_config = ConfigDict(extra="forbid")

    authorization_url: str = Field(..., description="Google OAuth 2.0 consent URL.")
    expires_in_seconds: int = Field(..., gt=0, description="Single-use OAuth state TTL in seconds.")


class GoogleCalendarCallbackResponse(BaseModel):
    """Safe summary returned after completing Google Calendar OAuth callback."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = True
    account_email: str
    selected_calendar_id: Optional[str] = None
    requires_calendar_selection: bool = True
    message: str


class GoogleCalendarStatusResponse(BaseModel):
    """Owner-facing safe integration status metadata (never exposes secrets/tokens)."""

    model_config = ConfigDict(extra="forbid")

    connected: bool
    account_email: Optional[str] = None
    selected_calendar_id: Optional[str] = None
    selected_calendar_name: Optional[str] = None
    calendar_provider: str
    requires_calendar_selection: bool = False
    status_message: Optional[str] = None


class GoogleCalendarItem(BaseModel):
    """Metadata describing an accessible calendar for the connected Google account."""

    model_config = ConfigDict(extra="forbid")

    id: str
    summary: str
    primary: bool = False
    time_zone: Optional[str] = None
    access_role: Optional[str] = None


class GoogleCalendarListResponse(BaseModel):
    """Owner-facing list of calendars from the connected Google account."""

    model_config = ConfigDict(extra="forbid")

    calendars: List[GoogleCalendarItem] = Field(default_factory=list)
    selected_calendar_id: Optional[str] = None


class GoogleCalendarSelectRequest(BaseModel):
    """Strict payload for selecting a target Google Calendar for the business."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    calendar_id: str = Field(..., min_length=1, max_length=255)

    @field_validator("calendar_id")
    @classmethod
    def validate_calendar_id_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("calendar_id cannot be blank.")
        return cleaned


class GoogleCalendarSelectResponse(BaseModel):
    """Confirmation returned after validating and saving a selected Google Calendar."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = True
    account_email: Optional[str] = None
    selected_calendar_id: str
    selected_calendar_name: str


class GoogleCalendarDisconnectResponse(BaseModel):
    """Safe confirmation returned after disconnecting Google Calendar."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = False
    disconnected: bool = True
    message: str
