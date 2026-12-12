"""Pydantic schemas for owner-scoped WhatsApp integration APIs (Phase 11 Stage 6)."""

from datetime import datetime
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.providers.messaging.base import (
    MessagingValidationError,
    normalize_whatsapp_recipient,
)

_META_ID_REGEX = re.compile(r"^[A-Za-z0-9_-]{3,64}$")


class WhatsAppConnectRequest(BaseModel):
    """Owner request payload for connecting or updating WhatsApp Cloud API credentials."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    phone_number_id: str = Field(
        ...,
        min_length=3,
        max_length=64,
        description="Meta WhatsApp Business Phone Number ID.",
    )
    waba_id: Optional[str] = Field(
        default=None,
        max_length=64,
        description="Optional Meta WhatsApp Business Account (WABA) ID.",
    )
    display_phone_number: Optional[str] = Field(
        default=None,
        max_length=32,
        description="Optional human-readable WhatsApp display phone number.",
    )
    access_token: SecretStr = Field(
        ...,
        min_length=10,
        max_length=4096,
        description="Meta WhatsApp Cloud API access token (stored encrypted, never returned).",
    )

    @field_validator("phone_number_id")
    @classmethod
    def validate_phone_number_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not _META_ID_REGEX.fullmatch(cleaned):
            raise ValueError(
                "phone_number_id must be 3-64 characters containing only letters, digits, hyphens, or underscores."
            )
        return cleaned

    @field_validator("waba_id")
    @classmethod
    def validate_waba_id(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if not _META_ID_REGEX.fullmatch(cleaned):
            raise ValueError(
                "waba_id must be 3-64 characters containing only letters, digits, hyphens, or underscores."
            )
        return cleaned

    @field_validator("display_phone_number")
    @classmethod
    def validate_display_phone_number(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > 32:
            raise ValueError("display_phone_number must not exceed 32 characters.")
        try:
            normalize_whatsapp_recipient(cleaned)
        except MessagingValidationError as exc:
            raise ValueError(
                "display_phone_number must be a valid phone number with 7 to 15 digits."
            ) from exc
        return cleaned

    @field_validator("access_token")
    @classmethod
    def validate_access_token(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if len(raw) < 10 or len(raw) > 4096:
            raise ValueError("access_token must be between 10 and 4096 characters.")
        if any(ch.isspace() for ch in raw):
            raise ValueError("access_token cannot contain whitespace characters.")
        return SecretStr(raw)


class WhatsAppIntegrationStatusResponse(BaseModel):
    """Owner-facing safe WhatsApp connection metadata (never includes tokens or app secrets)."""

    model_config = ConfigDict(extra="forbid")

    connected: bool
    is_enabled: bool
    has_access_token: bool
    phone_number_id: Optional[str] = None
    waba_id: Optional[str] = None
    display_phone_number: Optional[str] = None
    connected_at: Optional[datetime] = None
    whatsapp_provider: str
    webhook_configured: bool = False
    status_message: Optional[str] = None


class WhatsAppConnectResponse(BaseModel):
    """Safe confirmation returned after connecting WhatsApp Cloud API for the business."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = True
    is_enabled: bool = True
    has_access_token: bool = True
    phone_number_id: str
    waba_id: Optional[str] = None
    display_phone_number: Optional[str] = None
    connected_at: Optional[datetime] = None
    whatsapp_provider: str
    message: str


class WhatsAppDisconnectResponse(BaseModel):
    """Safe confirmation returned after disabling WhatsApp integration and clearing credentials."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = False
    is_enabled: bool = False
    disconnected: bool = True
    has_access_token: bool = False
    message: str
