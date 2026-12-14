"""Analytics service orchestrating daily snapshots, live merging, timezone grouping, and intents (Phase 15)."""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Set
import uuid
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AgentDeskException
from app.core.logging import logger
from app.models.analytics_snapshot import AnalyticsSnapshot
from app.models.business import (
    Business,
    DEFAULT_BUSINESS_TIMEZONE,
    validate_business_timezone,
)
from app.models.conversation import ConversationChannel
from app.orchestrator.routing import detect_intent
from app.orchestrator.schemas import IntentType
from app.repositories.analytics_repository import (
    AnalyticsRepository,
    analytics_repository as default_analytics_repository,
)
from app.schemas.analytics import (
    AnalyticsChannelBreakdownItem,
    AnalyticsFilterParams,
    AnalyticsIntentFilterParams,
    AnalyticsIntentItem,
    AnalyticsIntentsResponse,
    AnalyticsSnapshotCoverage,
    AnalyticsSummaryResponse,
    AnalyticsTimeseriesPoint,
    AnalyticsTimeseriesResponse,
    AnalyticsTotals,
    DEFAULT_ANALYTICS_RANGE_DAYS,
    MAX_ANALYTICS_RANGE_DAYS,
)

INTENT_LABELS: Dict[str, str] = {
    IntentType.FAQ.value: "FAQ & Business Info",
    IntentType.LEAD.value: "Pricing & Buying Interest",
    IntentType.APPOINTMENT.value: "Appointment Booking",
    IntentType.GENERAL.value: "Greetings & General",
    IntentType.UNKNOWN.value: "Other / Unclassified",
}

CHANNEL_LABELS: Dict[ConversationChannel, str] = {
    ConversationChannel.WEB: "Web Chat",
    ConversationChannel.WHATSAPP: "WhatsApp",
    ConversationChannel.VOICE: "Voice",
}


class AnalyticsServiceError(AgentDeskException):
    """Base domain exception for AnalyticsService operations."""


class AnalyticsValidationError(ValueError, AnalyticsServiceError):
    """Raised when analytics tenant context or date-range inputs are invalid."""


@dataclass(frozen=True)
class DailyBucket:
    date: date
    calls: int
    chats: int
    leads: int
    bookings: int
    top_intents: Dict[str, int]
    is_snapshot: bool


@dataclass(frozen=True)
class AnalyticsSnapshotRunSummary:
    businesses_scanned: int
    snapshots_upserted: int
    errors: int


def _resolve_business_tz(business: Business) -> str:
    raw_tz = getattr(business, "timezone", None) or DEFAULT_BUSINESS_TIMEZONE
    try:
        return validate_business_timezone(str(raw_tz))
    except ValueError:
        return DEFAULT_BUSINESS_TIMEZONE


def _utc_bounds_for_local_dates(
    *,
    tz_name: str,
    date_from: date,
    date_to: date,
) -> tuple[datetime, datetime]:
    tz_info = ZoneInfo(tz_name)
    local_start = datetime.combine(date_from, time.min, tzinfo=tz_info)
    local_end_excl = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=tz_info)
    return local_start.astimezone(timezone.utc), local_end_excl.astimezone(timezone.utc)


def _normalize_intent_map(raw: object) -> Dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    clean: Dict[str, int] = {}
    valid_keys = {item.value for item in IntentType}
    for key, val in raw.items():
        key_str = str(key).strip().lower()
        if key_str in valid_keys:
            try:
                int_val = int(val)
            except (TypeError, ValueError):
                int_val = 0
            if int_val > 0:
                clean[key_str] = int_val
    return clean


def _coerce_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class AnalyticsService:
    """Service computing tenant-scoped analytics summaries, timeseries, intents, and snapshots."""

    def __init__(
        self,
        analytics_repo: AnalyticsRepository = default_analytics_repository,
    ) -> None:
        self.analytics_repo = analytics_repo

    @staticmethod
    def _validate_business(business: Business) -> uuid.UUID:
        if (
            business is None
            or not getattr(business, "id", None)
            or not isinstance(business.id, uuid.UUID)
        ):
            raise AnalyticsValidationError("A valid active business is required.")
        return business.id

    @staticmethod
    def _resolve_date_range(
        *,
        tz_name: str,
        date_from: Optional[date],
        date_to: Optional[date],
        now_utc: datetime,
    ) -> tuple[date, date, date]:
        today_local = _coerce_utc(now_utc).astimezone(ZoneInfo(tz_name)).date()

        if date_from is None and date_to is None:
            resolved_to = today_local
            resolved_from = today_local - timedelta(days=DEFAULT_ANALYTICS_RANGE_DAYS - 1)
        elif date_from is not None and date_to is None:
            resolved_from = date_from
            if date_from > today_local:
                resolved_to = date_from
            else:
                max_to = date_from + timedelta(days=MAX_ANALYTICS_RANGE_DAYS - 1)
                resolved_to = min(today_local, max_to)
        elif date_from is None and date_to is not None:
            resolved_to = date_to
            resolved_from = date_to - timedelta(days=DEFAULT_ANALYTICS_RANGE_DAYS - 1)
        else:
            assert date_from is not None and date_to is not None
            resolved_from = date_from
            resolved_to = date_to

        if resolved_from > resolved_to:
            raise AnalyticsValidationError("date_from must be less than or equal to date_to.")
        if (resolved_to - resolved_from).days + 1 > MAX_ANALYTICS_RANGE_DAYS:
            raise AnalyticsValidationError(
                f"Analytics date range cannot exceed {MAX_ANALYTICS_RANGE_DAYS} days."
            )
        return resolved_from, resolved_to, today_local

    async def _compute_live_daily_map(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        tz_name: str,
        target_dates: Set[date],
        include_intents: bool,
    ) -> Dict[date, DailyBucket]:
        if not target_dates:
            return {}

        min_day = min(target_dates)
        max_day = max(target_dates)
        utc_start, utc_end_excl = _utc_bounds_for_local_dates(
            tz_name=tz_name,
            date_from=min_day,
            date_to=max_day,
        )

        conv_by_day = await self.analytics_repo.list_daily_conversation_counts(
            db,
            business_id=business_id,
            tz_name=tz_name,
            utc_start=utc_start,
            utc_end_excl=utc_end_excl,
        )
        leads_by_day = await self.analytics_repo.list_daily_lead_counts(
            db,
            business_id=business_id,
            tz_name=tz_name,
            utc_start=utc_start,
            utc_end_excl=utc_end_excl,
        )
        bookings_by_day = await self.analytics_repo.list_daily_booking_counts(
            db,
            business_id=business_id,
            tz_name=tz_name,
            utc_start=utc_start,
            utc_end_excl=utc_end_excl,
        )

        intents_by_day: Dict[date, Dict[str, int]] = {}
        if include_intents:
            tz_info = ZoneInfo(tz_name)
            msg_rows = await self.analytics_repo.list_user_messages_for_intents(
                db,
                business_id=business_id,
                utc_start=utc_start,
                utc_end_excl=utc_end_excl,
            )
            for content, created_at in msg_rows:
                local_day = _coerce_utc(created_at).astimezone(tz_info).date()
                if local_day not in target_dates:
                    continue
                intent_val = detect_intent(content).value
                day_intents = intents_by_day.setdefault(local_day, {})
                day_intents[intent_val] = day_intents.get(intent_val, 0) + 1

        buckets: Dict[date, DailyBucket] = {}
        for day in target_dates:
            conv_counts = conv_by_day.get(day, {})
            buckets[day] = DailyBucket(
                date=day,
                calls=conv_counts.get("calls", 0),
                chats=conv_counts.get("chats", 0),
                leads=leads_by_day.get(day, 0),
                bookings=bookings_by_day.get(day, 0),
                top_intents=intents_by_day.get(day, {}),
                is_snapshot=False,
            )
        return buckets

    async def _build_hybrid_daily_series(
        self,
        db: AsyncSession,
        *,
        business: Business,
        date_from: Optional[date],
        date_to: Optional[date],
        now_utc: Optional[datetime],
        include_intents: bool,
    ) -> tuple[uuid.UUID, str, date, date, List[DailyBucket], datetime]:
        business_id = self._validate_business(business)
        effective_now = _coerce_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
        tz_name = _resolve_business_tz(business)
        resolved_from, resolved_to, today_local = self._resolve_date_range(
            tz_name=tz_name,
            date_from=date_from,
            date_to=date_to,
            now_utc=effective_now,
        )

        num_days = (resolved_to - resolved_from).days + 1
        all_days = [resolved_from + timedelta(days=i) for i in range(num_days)]

        snapshots = await self.analytics_repo.list_snapshots_in_range(
            db,
            business_id=business_id,
            date_from=resolved_from,
            date_to=resolved_to,
        )
        # Never substitute partial snapshots for today or future dates; always query live for today+
        snapshots_by_date: Dict[date, AnalyticsSnapshot] = {
            snap.date: snap for snap in snapshots if snap.date < today_local
        }
        uncovered_dates: Set[date] = {
            day for day in all_days if day not in snapshots_by_date
        }

        live_by_day = await self._compute_live_daily_map(
            db,
            business_id=business_id,
            tz_name=tz_name,
            target_dates=uncovered_dates,
            include_intents=include_intents,
        )

        series: List[DailyBucket] = []
        for day in all_days:
            snap = snapshots_by_date.get(day)
            if snap is not None:
                series.append(
                    DailyBucket(
                        date=day,
                        calls=int(snap.calls),
                        chats=int(snap.chats),
                        leads=int(snap.leads),
                        bookings=int(snap.bookings),
                        top_intents=_normalize_intent_map(snap.top_intents),
                        is_snapshot=True,
                    )
                )
            else:
                live = live_by_day.get(day)
                series.append(
                    live
                    if live is not None
                    else DailyBucket(
                        date=day,
                        calls=0,
                        chats=0,
                        leads=0,
                        bookings=0,
                        top_intents={},
                        is_snapshot=False,
                    )
                )

        return business_id, tz_name, resolved_from, resolved_to, series, effective_now

    async def get_summary(
        self,
        db: AsyncSession,
        *,
        business: Business,
        filters: Optional[AnalyticsFilterParams] = None,
        now_utc: Optional[datetime] = None,
    ) -> AnalyticsSummaryResponse:
        """Returns tenant-scoped totals, channel breakdown, and snapshot coverage for `[date_from, date_to]`."""
        effective_filters = filters or AnalyticsFilterParams()
        (
            business_id,
            tz_name,
            resolved_from,
            resolved_to,
            series,
            effective_now,
        ) = await self._build_hybrid_daily_series(
            db,
            business=business,
            date_from=effective_filters.date_from,
            date_to=effective_filters.date_to,
            now_utc=now_utc,
            include_intents=False,
        )

        calls = sum(b.calls for b in series)
        chats = sum(b.chats for b in series)
        leads = sum(b.leads for b in series)
        bookings = sum(b.bookings for b in series)
        total_conversations = calls + chats
        snapshotted_days = sum(1 for b in series if b.is_snapshot)

        utc_start, utc_end_excl = _utc_bounds_for_local_dates(
            tz_name=tz_name,
            date_from=resolved_from,
            date_to=resolved_to,
        )
        channel_counts = await self.analytics_repo.get_channel_distribution(
            db,
            business_id=business_id,
            utc_start=utc_start,
            utc_end_excl=utc_end_excl,
        )
        channel_total = sum(channel_counts.values())

        channel_distribution = [
            AnalyticsChannelBreakdownItem(
                channel=channel,
                label=CHANNEL_LABELS[channel],
                count=channel_counts[channel.value],
                percentage=(
                    round((channel_counts[channel.value] / channel_total) * 100.0, 1)
                    if channel_total > 0
                    else 0.0
                ),
            )
            for channel in (
                ConversationChannel.WEB,
                ConversationChannel.WHATSAPP,
                ConversationChannel.VOICE,
            )
        ]

        return AnalyticsSummaryResponse(
            business_id=business_id,
            business_timezone=tz_name,
            date_from=resolved_from,
            date_to=resolved_to,
            totals=AnalyticsTotals(
                calls=calls,
                chats=chats,
                total_conversations=total_conversations,
                leads=leads,
                bookings=bookings,
            ),
            channel_distribution=channel_distribution,
            snapshot_coverage=AnalyticsSnapshotCoverage(
                days_in_range=len(series),
                snapshotted_days=snapshotted_days,
                live_days=len(series) - snapshotted_days,
            ),
            generated_at=effective_now,
        )

    async def get_timeseries(
        self,
        db: AsyncSession,
        *,
        business: Business,
        filters: Optional[AnalyticsFilterParams] = None,
        now_utc: Optional[datetime] = None,
    ) -> AnalyticsTimeseriesResponse:
        """Returns chronological daily points (zero-filled for quiet days) grouped in business timezone."""
        effective_filters = filters or AnalyticsFilterParams()
        (
            business_id,
            tz_name,
            resolved_from,
            resolved_to,
            series,
            effective_now,
        ) = await self._build_hybrid_daily_series(
            db,
            business=business,
            date_from=effective_filters.date_from,
            date_to=effective_filters.date_to,
            now_utc=now_utc,
            include_intents=False,
        )

        return AnalyticsTimeseriesResponse(
            business_id=business_id,
            business_timezone=tz_name,
            date_from=resolved_from,
            date_to=resolved_to,
            points=[
                AnalyticsTimeseriesPoint(
                    date=b.date,
                    calls=b.calls,
                    chats=b.chats,
                    leads=b.leads,
                    bookings=b.bookings,
                    is_snapshot=b.is_snapshot,
                )
                for b in series
            ],
            generated_at=effective_now,
        )

    async def get_intents(
        self,
        db: AsyncSession,
        *,
        business: Business,
        filters: Optional[AnalyticsIntentFilterParams] = None,
        now_utc: Optional[datetime] = None,
    ) -> AnalyticsIntentsResponse:
        """Returns ranked deterministic customer intents aggregated across snapshots + live messages."""
        effective_filters = filters or AnalyticsIntentFilterParams()
        (
            business_id,
            tz_name,
            resolved_from,
            resolved_to,
            series,
            effective_now,
        ) = await self._build_hybrid_daily_series(
            db,
            business=business,
            date_from=effective_filters.date_from,
            date_to=effective_filters.date_to,
            now_utc=now_utc,
            include_intents=True,
        )

        totals_by_intent: Dict[str, int] = {}
        for bucket in series:
            for intent_key, cnt in bucket.top_intents.items():
                totals_by_intent[intent_key] = totals_by_intent.get(intent_key, 0) + cnt

        grand_total = sum(totals_by_intent.values())
        sorted_intents = sorted(
            ((k, v) for k, v in totals_by_intent.items() if v > 0),
            key=lambda kv: (-kv[1], kv[0]),
        )[: effective_filters.limit]

        return AnalyticsIntentsResponse(
            business_id=business_id,
            business_timezone=tz_name,
            date_from=resolved_from,
            date_to=resolved_to,
            total_classified_turns=grand_total,
            items=[
                AnalyticsIntentItem(
                    intent=IntentType(intent_key),
                    label=INTENT_LABELS.get(intent_key, intent_key.title()),
                    count=count,
                    percentage=round((count / grand_total) * 100.0, 1)
                    if grand_total > 0
                    else 0.0,
                )
                for intent_key, count in sorted_intents
            ],
            generated_at=effective_now,
        )

    async def generate_snapshots_for_business(
        self,
        db: AsyncSession,
        *,
        business: Business,
        dates: Optional[List[date]] = None,
        now_utc: Optional[datetime] = None,
    ) -> List[AnalyticsSnapshot]:
        """Computes and idempotently upserts daily AnalyticsSnapshot rows for a single tenant."""
        business_id = self._validate_business(business)
        effective_now = _coerce_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
        tz_name = _resolve_business_tz(business)
        today_local = effective_now.astimezone(ZoneInfo(tz_name)).date()

        target_dates = sorted(
            set(dates)
            if dates is not None
            else {today_local - timedelta(days=1), today_local}
        )
        if not target_dates:
            return []

        live_by_day = await self._compute_live_daily_map(
            db,
            business_id=business_id,
            tz_name=tz_name,
            target_dates=set(target_dates),
            include_intents=True,
        )

        saved: List[AnalyticsSnapshot] = []
        for day in target_dates:
            bucket = live_by_day[day]
            snap = await self.analytics_repo.upsert_snapshot(
                db,
                business_id=business_id,
                snapshot_date=day,
                calls=bucket.calls,
                chats=bucket.chats,
                leads=bucket.leads,
                bookings=bucket.bookings,
                top_intents=bucket.top_intents,
            )
            saved.append(snap)
        return saved

    async def generate_daily_snapshots_batch(
        self,
        session_factory,
        *,
        now_utc: Optional[datetime] = None,
        batch_size: int = 100,
        business_ids: Optional[Sequence[uuid.UUID]] = None,
    ) -> AnalyticsSnapshotRunSummary:
        """Iterates active businesses in batches, upserting yesterday & today local snapshots safely."""
        effective_now = _coerce_utc(now_utc) if now_utc is not None else datetime.now(timezone.utc)
        businesses_scanned = 0
        snapshots_upserted = 0
        errors = 0
        offset = 0

        while True:
            async with session_factory() as db:
                businesses = await self.analytics_repo.list_active_businesses_batch(
                    db,
                    limit=batch_size,
                    offset=offset,
                    business_ids=business_ids,
                )
            if not businesses:
                break

            for biz in businesses:
                businesses_scanned += 1
                try:
                    async with session_factory() as biz_db:
                        saved = await self.generate_snapshots_for_business(
                            biz_db,
                            business=biz,
                            now_utc=effective_now,
                        )
                        await biz_db.commit()
                        snapshots_upserted += len(saved)
                except Exception as exc:
                    errors += 1
                    logger.warning(
                        "Failed generating analytics snapshot business_id=%s error_type=%s",
                        getattr(biz, "id", None),
                        type(exc).__name__,
                    )

            if len(businesses) < batch_size:
                break
            offset += batch_size

        return AnalyticsSnapshotRunSummary(
            businesses_scanned=businesses_scanned,
            snapshots_upserted=snapshots_upserted,
            errors=errors,
        )


analytics_service = AnalyticsService()
