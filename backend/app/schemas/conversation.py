"""Pydantic schemas for Phase 13 Conversation History APIs."""

from datetime import datetime
import enum
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.validators import (
    MAX_SEARCH_QUERY_LENGTH,
    normalize_filter_datetime,
    normalize_search_query,
)
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.message import MessageDeliveryStatus, MessageRole
from app.orchestrator.schemas import LanguageCode


class ConversationSortField(str, enum.Enum):
    """Allowlisted sort columns for conversation history queries."""

    STARTED_AT = "started_at"
    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"


class ConversationSortOrder(str, enum.Enum):
    """Allowlisted sort directions."""

    ASC = "asc"
    DESC = "desc"


VALID_CONVERSATION_CHANNELS = frozenset(item.value for item in ConversationChannel)
VALID_CONVERSATION_STATUSES = frozenset(item.value for item in ConversationStatus)
VALID_CONVERSATION_LANGUAGES = frozenset(item.value for item in LanguageCode)
VALID_CONVERSATION_SORT_FIELDS = frozenset(item.value for item in ConversationSortField)
VALID_CONVERSATION_SORT_ORDERS = frozenset(item.value for item in ConversationSortOrder)


class ConversationFilterParams(BaseModel):
    """Validated query parameters for listing tenant-scoped conversations."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    channel: Optional[ConversationChannel] = Field(
        default=None,
        description="Filter by channel ('web', 'whatsapp', 'voice').",
    )
    language: Optional[str] = Field(
        default=None,
        description="Filter by conversation language ('en', 'ur', 'mixed').",
    )
    status: Optional[ConversationStatus] = Field(
        default=None,
        description="Filter by conversation status ('active', 'completed', 'abandoned', 'failed').",
    )
    q: Optional[str] = Field(
        default=None,
        max_length=MAX_SEARCH_QUERY_LENGTH,
        description="Keyword search across messages, summary, and linked customer/lead/appointment.",
    )
    date_from: Optional[datetime] = Field(
        default=None,
        description="Inclusive lower bound for conversation start timestamp (ISO-8601).",
    )
    date_to: Optional[datetime] = Field(
        default=None,
        description="Inclusive upper bound for conversation start timestamp (ISO-8601).",
    )
    sort: ConversationSortField = Field(
        default=ConversationSortField.STARTED_AT,
        description="Allowlisted sort field ('started_at', 'created_at', 'updated_at').",
    )
    order: ConversationSortOrder = Field(
        default=ConversationSortOrder.DESC,
        description="Sort direction ('asc' or 'desc').",
    )
    limit: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Maximum conversations per page (1-100).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Pagination offset (>= 0).",
    )

    @field_validator("channel", mode="before")
    @classmethod
    def validate_channel(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, ConversationChannel):
            return v.value
        if not isinstance(v, str):
            raise ValueError("Invalid conversation channel.")
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if cleaned not in VALID_CONVERSATION_CHANNELS:
            raise ValueError(
                f"Invalid channel. Allowed values: {sorted(VALID_CONVERSATION_CHANNELS)}."
            )
        return cleaned

    @field_validator("language", mode="before")
    @classmethod
    def validate_language(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Invalid conversation language.")
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if cleaned not in VALID_CONVERSATION_LANGUAGES:
            raise ValueError(
                f"Invalid language. Allowed values: {sorted(VALID_CONVERSATION_LANGUAGES)}."
            )
        return cleaned

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, ConversationStatus):
            return v.value
        if not isinstance(v, str):
            raise ValueError("Invalid conversation status.")
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if cleaned not in VALID_CONVERSATION_STATUSES:
            raise ValueError(
                f"Invalid status. Allowed values: {sorted(VALID_CONVERSATION_STATUSES)}."
            )
        return cleaned

    @field_validator("q", mode="before")
    @classmethod
    def validate_query(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        return normalize_search_query(
            v if isinstance(v, str) else None,
            min_length=1,
            max_length=MAX_SEARCH_QUERY_LENGTH,
            allow_empty=True,
        )

    @field_validator("sort", mode="before")
    @classmethod
    def validate_sort(cls, v: object) -> str:
        if isinstance(v, ConversationSortField):
            return v.value
        if not isinstance(v, str) or v.strip().lower() not in VALID_CONVERSATION_SORT_FIELDS:
            raise ValueError(
                f"Invalid sort field. Allowed values: {sorted(VALID_CONVERSATION_SORT_FIELDS)}."
            )
        return v.strip().lower()

    @field_validator("order", mode="before")
    @classmethod
    def validate_order(cls, v: object) -> str:
        if isinstance(v, ConversationSortOrder):
            return v.value
        if not isinstance(v, str) or v.strip().lower() not in VALID_CONVERSATION_SORT_ORDERS:
            raise ValueError(
                f"Invalid sort order. Allowed values: {sorted(VALID_CONVERSATION_SORT_ORDERS)}."
            )
        return v.strip().lower()

    @model_validator(mode="after")
    def validate_date_range(self) -> "ConversationFilterParams":
        normalized_from = normalize_filter_datetime(self.date_from)
        normalized_to = normalize_filter_datetime(self.date_to)
        object.__setattr__(self, "date_from", normalized_from)
        object.__setattr__(self, "date_to", normalized_to)
        if normalized_from is not None and normalized_to is not None:
            if normalized_from > normalized_to:
                raise ValueError("date_from must be less than or equal to date_to.")
        return self


class ConversationMessageFilterParams(BaseModel):
    """Validated pagination parameters for listing messages inside a conversation."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        default=50,
        ge=1,
        le=100,
        description="Maximum messages per page (1-100).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Pagination offset (>= 0).",
    )


class ConversationMessageResponse(BaseModel):
    """Sanitized message schema for conversation transcript views across channels."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    id: uuid.UUID
    conversation_id: uuid.UUID
    business_id: uuid.UUID
    role: MessageRole
    content: str
    reply_to_id: Optional[uuid.UUID] = None
    delivery_status: Optional[MessageDeliveryStatus] = None
    delivery_status_updated_at: Optional[datetime] = None
    created_at: datetime


class ConversationLinkedLead(BaseModel):
    """Sanitized lead summary linked to a conversation."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    name: Optional[str] = None
    contact: Optional[str] = None
    need: Optional[str] = None
    score: str
    status: str


class ConversationLinkedAppointment(BaseModel):
    """Sanitized appointment summary linked to a conversation."""

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: uuid.UUID
    customer_name: str
    service: Optional[str] = None
    scheduled_at: datetime
    duration_minutes: int
    status: str


class ConversationSummaryItem(BaseModel):
    """Tenant-scoped conversation list item with safe metadata and preview."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    channel: ConversationChannel
    language: str
    status: ConversationStatus
    started_at: datetime
    ended_at: Optional[datetime] = None
    outcome: Optional[str] = None
    summary: Optional[str] = None
    external_contact_id: Optional[str] = None
    customer_name: Optional[str] = None
    customer_contact: Optional[str] = None
    linked_lead: Optional[ConversationLinkedLead] = None
    linked_appointments: List[ConversationLinkedAppointment] = Field(default_factory=list)
    message_count: int = 0
    last_message_preview: Optional[str] = None
    last_message_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    """Paginated response wrapper matching AgentDesk API conventions."""

    model_config = ConfigDict(extra="forbid")

    items: List[ConversationSummaryItem]
    total: int
    limit: int
    offset: int


class ConversationDetailResponse(BaseModel):
    """Detailed tenant-scoped conversation view with ordered messages."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    channel: ConversationChannel
    language: str
    status: ConversationStatus
    started_at: datetime
    ended_at: Optional[datetime] = None
    outcome: Optional[str] = None
    summary: Optional[str] = None
    external_contact_id: Optional[str] = None
    customer_name: Optional[str] = None
    customer_contact: Optional[str] = None
    linked_lead: Optional[ConversationLinkedLead] = None
    linked_appointments: List[ConversationLinkedAppointment] = Field(default_factory=list)
    message_count: int = 0
    messages: List[ConversationMessageResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ConversationMessagesResponse(BaseModel):
    """Paginated chronological message listing for a conversation."""

    model_config = ConfigDict(extra="forbid")

    conversation_id: uuid.UUID
    items: List[ConversationMessageResponse]
    total: int
    limit: int
    offset: int


__all__ = [
    "ConversationSortField",
    "ConversationSortOrder",
    "VALID_CONVERSATION_CHANNELS",
    "VALID_CONVERSATION_STATUSES",
    "VALID_CONVERSATION_LANGUAGES",
    "VALID_CONVERSATION_SORT_FIELDS",
    "VALID_CONVERSATION_SORT_ORDERS",
    "ConversationFilterParams",
    "ConversationMessageFilterParams",
    "ConversationMessageResponse",
    "ConversationLinkedLead",
    "ConversationLinkedAppointment",
    "ConversationSummaryItem",
    "ConversationListResponse",
    "ConversationDetailResponse",
    "ConversationMessagesResponse",
]
