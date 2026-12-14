"""Pydantic request filter and response schemas for Phase 15 Analytics APIs."""

from datetime import date, datetime
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.conversation import ConversationChannel
from app.orchestrator.schemas import IntentType

DEFAULT_ANALYTICS_RANGE_DAYS: int = 30
MAX_ANALYTICS_RANGE_DAYS: int = 365


class AnalyticsFilterParams(BaseModel):
    """Validated query date-range parameters for tenant analytics endpoints."""

    model_config = ConfigDict(extra="forbid")

    date_from: Optional[date] = Field(
        default=None,
        description="Inclusive start calendar date in the business timezone (YYYY-MM-DD).",
    )
    date_to: Optional[date] = Field(
        default=None,
        description="Inclusive end calendar date in the business timezone (YYYY-MM-DD).",
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> "AnalyticsFilterParams":
        if self.date_from is not None and self.date_to is not None:
            if self.date_from > self.date_to:
                raise ValueError("date_from must be less than or equal to date_to.")
            if (self.date_to - self.date_from).days + 1 > MAX_ANALYTICS_RANGE_DAYS:
                raise ValueError(
                    f"Analytics date range cannot exceed {MAX_ANALYTICS_RANGE_DAYS} days."
                )
        return self


class AnalyticsIntentFilterParams(AnalyticsFilterParams):
    """Validated query parameters for top customer intents endpoint."""

    limit: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum number of intent entries to return (1-20).",
    )


class AnalyticsTotals(BaseModel):
    """Aggregated activity totals across the selected business date range."""

    model_config = ConfigDict(extra="forbid")

    calls: int = 0
    chats: int = 0
    total_conversations: int = 0
    leads: int = 0
    bookings: int = 0


class AnalyticsChannelBreakdownItem(BaseModel):
    """Conversation distribution count and share for one channel."""

    model_config = ConfigDict(extra="forbid")

    channel: ConversationChannel
    label: str
    count: int = 0
    percentage: float = 0.0


class AnalyticsSnapshotCoverage(BaseModel):
    """Transparency metadata showing persisted snapshot vs live day coverage."""

    model_config = ConfigDict(extra="forbid")

    days_in_range: int = 0
    snapshotted_days: int = 0
    live_days: int = 0


class AnalyticsSummaryResponse(BaseModel):
    """Response for GET /api/v1/analytics/summary."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    business_timezone: str
    date_from: date
    date_to: date
    totals: AnalyticsTotals
    channel_distribution: List[AnalyticsChannelBreakdownItem] = Field(default_factory=list)
    snapshot_coverage: AnalyticsSnapshotCoverage
    generated_at: datetime


class AnalyticsTimeseriesPoint(BaseModel):
    """Single day bucket in the tenant-scoped activity timeseries."""

    model_config = ConfigDict(extra="forbid")

    date: date
    calls: int = 0
    chats: int = 0
    leads: int = 0
    bookings: int = 0
    is_snapshot: bool = False


class AnalyticsTimeseriesResponse(BaseModel):
    """Response for GET /api/v1/analytics/timeseries."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    business_timezone: str
    date_from: date
    date_to: date
    points: List[AnalyticsTimeseriesPoint] = Field(default_factory=list)
    generated_at: datetime


class AnalyticsIntentItem(BaseModel):
    """Aggregated customer intent count and percentage."""

    model_config = ConfigDict(extra="forbid")

    intent: IntentType
    label: str
    count: int = 0
    percentage: float = 0.0


class AnalyticsIntentsResponse(BaseModel):
    """Response for GET /api/v1/analytics/intents."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    business_timezone: str
    date_from: date
    date_to: date
    total_classified_turns: int = 0
    items: List[AnalyticsIntentItem] = Field(default_factory=list)
    generated_at: datetime


__all__ = [
    "AnalyticsChannelBreakdownItem",
    "AnalyticsFilterParams",
    "AnalyticsIntentFilterParams",
    "AnalyticsIntentItem",
    "AnalyticsIntentsResponse",
    "AnalyticsSnapshotCoverage",
    "AnalyticsSummaryResponse",
    "AnalyticsTimeseriesPoint",
    "AnalyticsTimeseriesResponse",
    "AnalyticsTotals",
    "DEFAULT_ANALYTICS_RANGE_DAYS",
    "MAX_ANALYTICS_RANGE_DAYS",
]
