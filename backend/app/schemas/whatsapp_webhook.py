"""Typed Pydantic schemas for Meta WhatsApp Cloud API webhooks (Phase 11 Stage 3)."""

from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class WhatsAppWebhookMetadata(BaseModel):
    """Verified Meta metadata identifying the receiving business phone number."""

    model_config = ConfigDict(extra="ignore")

    display_phone_number: Optional[str] = Field(default=None, max_length=64)
    phone_number_id: str = Field(..., min_length=1, max_length=64)

    @field_validator("phone_number_id")
    @classmethod
    def validate_phone_number_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("metadata.phone_number_id cannot be blank.")
        return cleaned


class WhatsAppWebhookTextBody(BaseModel):
    """Text payload inside an inbound WhatsApp message."""

    model_config = ConfigDict(extra="ignore")

    body: str = Field(..., min_length=1, max_length=4096)


class WhatsAppWebhookMediaBody(BaseModel):
    """Optional media metadata carrying an optional customer caption."""

    model_config = ConfigDict(extra="ignore")

    caption: Optional[str] = Field(default=None, max_length=4096)


class WhatsAppWebhookContactProfile(BaseModel):
    """Optional sender profile metadata."""

    model_config = ConfigDict(extra="ignore")

    name: Optional[str] = Field(default=None, max_length=255)


class WhatsAppWebhookContact(BaseModel):
    """Optional contact block in Meta change value."""

    model_config = ConfigDict(extra="ignore")

    wa_id: Optional[str] = Field(default=None, max_length=64)
    profile: Optional[WhatsAppWebhookContactProfile] = None


class WhatsAppWebhookMessage(BaseModel):
    """Inbound WhatsApp message entry from `value.messages[]`."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str = Field(..., min_length=1, max_length=255)
    from_number: str = Field(..., alias="from", min_length=1, max_length=64)
    timestamp: Optional[str] = Field(default=None, max_length=64)
    type: str = Field(..., min_length=1, max_length=64)
    text: Optional[WhatsAppWebhookTextBody] = None
    image: Optional[WhatsAppWebhookMediaBody] = None
    video: Optional[WhatsAppWebhookMediaBody] = None
    document: Optional[WhatsAppWebhookMediaBody] = None

    def extract_media_caption(self) -> Optional[str]:
        """Return stripped caption from supported media attachments if present."""
        for media in (self.image, self.video, self.document):
            if media is not None and isinstance(media.caption, str):
                cleaned = media.caption.strip()
                if cleaned:
                    return cleaned
        return None

    @field_validator("id", "from_number", "type")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned


class WhatsAppWebhookStatusError(BaseModel):
    """Optional Meta delivery failure code inside `statuses[].errors[]`."""

    model_config = ConfigDict(extra="ignore")

    code: Optional[int] = None
    title: Optional[str] = Field(default=None, max_length=255)


class WhatsAppWebhookStatus(BaseModel):
    """Outbound delivery status callback entry from `value.statuses[]`."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=255)
    status: str = Field(..., min_length=1, max_length=32)
    timestamp: Optional[str] = Field(default=None, max_length=64)
    recipient_id: Optional[str] = Field(default=None, max_length=64)
    errors: List[WhatsAppWebhookStatusError] = Field(default_factory=list)

    @field_validator("id", "status")
    @classmethod
    def strip_status_fields(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Status field cannot be blank.")
        return cleaned


class WhatsAppWebhookValue(BaseModel):
    """Change `value` object carrying metadata, inbound messages, and/or status updates."""

    model_config = ConfigDict(extra="ignore")

    messaging_product: Optional[str] = Field(default=None, max_length=32)
    metadata: WhatsAppWebhookMetadata
    contacts: List[WhatsAppWebhookContact] = Field(default_factory=list)
    messages: List[WhatsAppWebhookMessage] = Field(default_factory=list)
    statuses: List[WhatsAppWebhookStatus] = Field(default_factory=list)


class WhatsAppWebhookChange(BaseModel):
    """Individual change entry within a webhook `entry`."""

    model_config = ConfigDict(extra="ignore")

    field: str = Field(..., min_length=1, max_length=64)
    value: Optional[WhatsAppWebhookValue] = None


class WhatsAppWebhookEntry(BaseModel):
    """Top-level `entry[]` item representing a WABA notification batch."""

    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=128)
    changes: List[WhatsAppWebhookChange] = Field(default_factory=list)


class WhatsAppWebhookPayload(BaseModel):
    """Root Meta WhatsApp Business Cloud API webhook POST payload."""

    model_config = ConfigDict(extra="ignore")

    object: Literal["whatsapp_business_account"]
    entry: List[WhatsAppWebhookEntry] = Field(..., min_length=1)


class WhatsAppWebhookAckResponse(BaseModel):
    """Sanitized acknowledgement response returned to Meta after webhook ingestion."""

    status: Literal["ok"] = "ok"
    processed_events: int = 0
    duplicate_events: int = 0
    inbound_message_events: int = 0
    status_events: int = 0
    ignored_events: int = 0
