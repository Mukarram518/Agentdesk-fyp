"""Pydantic schemas for Phase 17 Stage 3 owner Global Search API."""

from datetime import datetime
import enum
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.validators import MAX_SEARCH_QUERY_LENGTH, normalize_search_query


class SearchEntityType(str, enum.Enum):
    """Supported entity categories returned by Global Search."""

    CONVERSATION = "conversation"
    LEAD = "lead"
    APPOINTMENT = "appointment"
    KNOWLEDGE = "knowledge"


class GlobalSearchParams(BaseModel):
    """Validated query parameters for Global Search."""

    model_config = ConfigDict(extra="forbid")

    q: str = Field(..., min_length=1, max_length=MAX_SEARCH_QUERY_LENGTH)
    limit: int = Field(default=5, ge=1, le=20)

    @field_validator("q", mode="before")
    @classmethod
    def validate_query(cls, v: object) -> str:
        cleaned = normalize_search_query(
            v if isinstance(v, str) else None,
            min_length=1,
            max_length=MAX_SEARCH_QUERY_LENGTH,
            allow_empty=False,
        )
        assert cleaned is not None
        return cleaned


class GlobalSearchResultItem(BaseModel):
    """Owner-friendly search result item scoped strictly to the owner's business."""

    model_config = ConfigDict(extra="forbid")

    entity_type: SearchEntityType
    id: uuid.UUID
    title: str
    subtitle: Optional[str] = None
    badge: Optional[str] = None
    href: str
    timestamp: Optional[datetime] = None


class GlobalSearchResponse(BaseModel):
    """Grouped Global Search results across Conversations, Leads, Appointments, and Knowledge Base."""

    model_config = ConfigDict(extra="forbid")

    query: str
    limit: int
    total: int
    conversations: List[GlobalSearchResultItem] = Field(default_factory=list)
    leads: List[GlobalSearchResultItem] = Field(default_factory=list)
    appointments: List[GlobalSearchResultItem] = Field(default_factory=list)
    knowledge: List[GlobalSearchResultItem] = Field(default_factory=list)
