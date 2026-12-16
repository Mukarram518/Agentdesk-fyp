"""Pydantic schemas for AgentDesk Lead capture, validation, and responses (Phase 8.1)."""

from datetime import datetime
import enum
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.validators import normalize_filter_datetime
from app.models.conversation import ConversationChannel
from app.models.lead import (
    LeadScore,
    LeadStatus,
    VALID_LEAD_SCORES,
    VALID_LEAD_SOURCE_CHANNELS,
    VALID_LEAD_STATUSES,
)


def _normalize_optional_text(value: Optional[str], *, max_length: int, field_name: str) -> Optional[str]:
    """Strips optional string values, converts blank strings to None, and enforces max length."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned


def _normalize_buying_signals(value: Optional[List[str]]) -> List[str]:
    """Normalizes and deduplicates buying-signal strings."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("buying_signals must be a list of strings.")
    cleaned_signals: List[str] = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Each buying signal must be a string.")
        cleaned = item.strip()
        if cleaned and cleaned not in seen:
            if len(cleaned) > 100:
                raise ValueError("Each buying signal must not exceed 100 characters.")
            seen.add(cleaned)
            cleaned_signals.append(cleaned)
    if len(cleaned_signals) > 20:
        raise ValueError("At most 20 buying signals may be recorded.")
    return cleaned_signals


class LeadCreate(BaseModel):
    """Validated lead capture input contract.

    Security guarantees:
    - `extra='forbid'` rejects unexpected fields such as client-supplied `business_id`
      or authoritative `score`.
    - `business_id` and `score` are assigned strictly server-side.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    conversation_id: Optional[uuid.UUID] = Field(
        default=None,
        description="Optional originating conversation UUID (tenant-validated server-side).",
    )
    name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Captured customer name.",
    )
    contact: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Captured customer phone number or email address.",
    )
    need: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Captured customer requirement or service interest.",
    )
    buying_signals: List[str] = Field(
        default_factory=list,
        description="Validated structured buying-signal tags observed by the backend.",
    )
    source_channel: ConversationChannel = Field(
        default=ConversationChannel.WEB,
        description="Originating customer interaction channel ('web', 'whatsapp', 'voice').",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=255, field_name="name")

    @field_validator("contact")
    @classmethod
    def validate_contact(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=255, field_name="contact")

    @field_validator("need")
    @classmethod
    def validate_need(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=4000, field_name="need")

    @field_validator("buying_signals")
    @classmethod
    def validate_buying_signals(cls, v: List[str]) -> List[str]:
        return _normalize_buying_signals(v)

    @field_validator("source_channel", mode="before")
    @classmethod
    def validate_source_channel(cls, v: object) -> str:
        if isinstance(v, ConversationChannel):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_SOURCE_CHANNELS:
            raise ValueError(
                f"Invalid source_channel. Allowed values: {sorted(VALID_LEAD_SOURCE_CHANNELS)}."
            )
        return v.strip()


class LeadUpdate(BaseModel):
    """Validated partial update contract for mutable lead details.

    Security guarantees:
    - `extra='forbid'` rejects unexpected fields including `business_id`,
      `conversation_id`, or client-overridden `score`.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    name: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated customer name.",
    )
    contact: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Updated customer contact information.",
    )
    need: Optional[str] = Field(
        default=None,
        max_length=4000,
        description="Updated customer requirement summary.",
    )
    buying_signals: Optional[List[str]] = Field(
        default=None,
        description="Updated structured buying-signal tags.",
    )
    status: Optional[LeadStatus] = Field(
        default=None,
        description="Updated lifecycle status ('new', 'contacted', 'qualified', 'converted', 'lost').",
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=255, field_name="name")

    @field_validator("contact")
    @classmethod
    def validate_contact(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=255, field_name="contact")

    @field_validator("need")
    @classmethod
    def validate_need(cls, v: Optional[str]) -> Optional[str]:
        return _normalize_optional_text(v, max_length=4000, field_name="need")

    @field_validator("buying_signals")
    @classmethod
    def validate_buying_signals(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        return _normalize_buying_signals(v)

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, LeadStatus):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_STATUSES:
            raise ValueError(
                f"Invalid lead status. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
            )
        return v.strip()


class LeadStatusUpdate(BaseModel):
    """Validated owner status transition payload (`PATCH /api/v1/leads/{lead_id}`)."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    status: LeadStatus = Field(
        ...,
        description="Target lead status ('new', 'contacted', 'qualified', 'converted', 'lost').",
    )

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, v: object) -> str:
        if isinstance(v, LeadStatus):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_STATUSES:
            raise ValueError(
                f"Invalid lead status. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
            )
        return v.strip()


class LeadSortField(str, enum.Enum):
    """Allowlisted sortable fields for tenant lead listing and export."""

    CREATED_AT = "created_at"
    UPDATED_AT = "updated_at"
    SCORE = "score"
    STATUS = "status"


class SortOrder(str, enum.Enum):
    """Allowed sort directions."""

    ASC = "asc"
    DESC = "desc"


VALID_LEAD_SORT_FIELDS = frozenset(item.value for item in LeadSortField)
VALID_SORT_ORDERS = frozenset(item.value for item in SortOrder)


class LeadFilterParams(BaseModel):
    """Validated query filter, sorting, and pagination parameters for listing tenant leads."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    status: Optional[LeadStatus] = Field(
        default=None,
        description="Optional filter by exact lowercase lead status.",
    )
    score: Optional[LeadScore] = Field(
        default=None,
        description="Optional filter by exact lowercase lead score ('hot', 'warm', 'cold').",
    )
    date_from: Optional[datetime] = Field(
        default=None,
        description="Optional inclusive lower bound for lead creation timestamp.",
    )
    date_to: Optional[datetime] = Field(
        default=None,
        description="Optional inclusive upper bound for lead creation timestamp.",
    )
    sort: LeadSortField = Field(
        default=LeadSortField.CREATED_AT,
        description="Allowlisted sort column ('created_at', 'updated_at', 'score', 'status').",
    )
    order: SortOrder = Field(
        default=SortOrder.DESC,
        description="Sort direction ('asc' or 'desc').",
    )
    limit: int = Field(
        default=50,
        ge=1,
        le=200,
        description="Maximum leads per page (1-200).",
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Pagination offset (>= 0).",
    )

    @field_validator("status", mode="before")
    @classmethod
    def validate_status(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, LeadStatus):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_STATUSES:
            raise ValueError(
                f"Invalid lead status. Allowed values: {sorted(VALID_LEAD_STATUSES)}."
            )
        return v.strip()

    @field_validator("score", mode="before")
    @classmethod
    def validate_score(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, LeadScore):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_SCORES:
            raise ValueError(
                f"Invalid lead score. Allowed values: {sorted(VALID_LEAD_SCORES)}."
            )
        return v.strip()

    @field_validator("sort", mode="before")
    @classmethod
    def validate_sort(cls, v: object) -> str:
        if isinstance(v, LeadSortField):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_LEAD_SORT_FIELDS:
            raise ValueError(
                f"Invalid sort field. Allowed values: {sorted(VALID_LEAD_SORT_FIELDS)}."
            )
        return v.strip()

    @field_validator("order", mode="before")
    @classmethod
    def validate_order(cls, v: object) -> str:
        if isinstance(v, SortOrder):
            return v.value
        if not isinstance(v, str) or v.strip() not in VALID_SORT_ORDERS:
            raise ValueError(
                f"Invalid sort order. Allowed values: {sorted(VALID_SORT_ORDERS)}."
            )
        return v.strip()

    @model_validator(mode="after")
    def validate_date_range(self) -> "LeadFilterParams":
        normalized_from = normalize_filter_datetime(self.date_from)
        normalized_to = normalize_filter_datetime(self.date_to)
        object.__setattr__(self, "date_from", normalized_from)
        object.__setattr__(self, "date_to", normalized_to)
        if normalized_from is not None and normalized_to is not None:
            if normalized_from > normalized_to:
                raise ValueError("date_from must be less than or equal to date_to.")
        return self


class LeadResponse(BaseModel):
    """Serialized Lead representation returned by repository/service/API layers."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    id: uuid.UUID
    business_id: uuid.UUID
    conversation_id: Optional[uuid.UUID] = None
    name: Optional[str] = None
    contact: Optional[str] = None
    need: Optional[str] = None
    score: LeadScore
    status: LeadStatus
    buying_signals: List[str] = Field(default_factory=list)
    source_channel: ConversationChannel
    notified_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class LeadListResponse(BaseModel):
    """Paginated response wrapper for tenant-scoped lead listings."""

    model_config = ConfigDict(extra="forbid")

    items: List[LeadResponse]
    total: int
    limit: int
    offset: int


__all__ = [
    "LeadScore",
    "LeadStatus",
    "LeadSortField",
    "SortOrder",
    "VALID_LEAD_SORT_FIELDS",
    "VALID_SORT_ORDERS",
    "LeadCreate",
    "LeadUpdate",
    "LeadStatusUpdate",
    "LeadFilterParams",
    "LeadResponse",
    "LeadListResponse",
]
