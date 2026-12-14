"""Analytics database repository for daily snapshots and tenant-scoped aggregations (Phase 15)."""

from datetime import date, datetime, timezone
from typing import Dict, List, Optional, Sequence, Tuple
import uuid

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.analytics_snapshot import AnalyticsSnapshot
from app.models.appointment import Appointment
from app.models.business import Business
from app.models.conversation import Conversation, ConversationChannel
from app.models.lead import Lead
from app.models.message import Message, MessageRole

MAX_INTENT_SCAN_ROWS: int = 20_000


def _validate_business_id(business_id: uuid.UUID) -> None:
    if not business_id or not isinstance(business_id, uuid.UUID):
        raise ValueError("A valid business_id UUID is required.")


class AnalyticsRepository:
    """Repository managing persisted daily AnalyticsSnapshot records and bounded tenant aggregates."""

    async def upsert_snapshot(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        snapshot_date: date,
        calls: int,
        chats: int,
        leads: int,
        bookings: int,
        top_intents: Optional[Dict[str, int]] = None,
    ) -> AnalyticsSnapshot:
        """Idempotently inserts or updates one daily AnalyticsSnapshot for `(business_id, snapshot_date)`."""
        _validate_business_id(business_id)
        if not isinstance(snapshot_date, date):
            raise ValueError("snapshot_date must be a valid date.")
        for metric_name, metric_val in (
            ("calls", calls),
            ("chats", chats),
            ("leads", leads),
            ("bookings", bookings),
        ):
            if metric_val < 0:
                raise ValueError(f"{metric_name} must be >= 0.")

        now_utc = datetime.now(timezone.utc)
        insert_stmt = pg_insert(AnalyticsSnapshot).values(
            business_id=business_id,
            date=snapshot_date,
            calls=calls,
            chats=chats,
            leads=leads,
            bookings=bookings,
            top_intents=dict(top_intents) if top_intents is not None else {},
            created_at=now_utc,
            updated_at=now_utc,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=["business_id", "date"],
            set_={
                "calls": insert_stmt.excluded.calls,
                "chats": insert_stmt.excluded.chats,
                "leads": insert_stmt.excluded.leads,
                "bookings": insert_stmt.excluded.bookings,
                "top_intents": insert_stmt.excluded.top_intents,
                "updated_at": now_utc,
            },
        ).returning(AnalyticsSnapshot)

        row = (await db.execute(upsert_stmt)).scalar_one()
        return row

    async def list_snapshots_in_range(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        date_from: date,
        date_to: date,
    ) -> List[AnalyticsSnapshot]:
        """Returns persisted daily snapshots strictly for `business_id` in `[date_from, date_to]`."""
        _validate_business_id(business_id)
        stmt = (
            select(AnalyticsSnapshot)
            .where(
                AnalyticsSnapshot.business_id == business_id,
                AnalyticsSnapshot.date >= date_from,
                AnalyticsSnapshot.date <= date_to,
            )
            .order_by(AnalyticsSnapshot.date.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def list_daily_conversation_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        tz_name: str,
        utc_start: datetime,
        utc_end_excl: datetime,
    ) -> Dict[date, Dict[str, int]]:
        """Groups conversation calls/chats by business-local calendar date within `[utc_start, utc_end_excl)`."""
        _validate_business_id(business_id)
        local_day = func.date(func.timezone(tz_name, Conversation.started_at))
        stmt = (
            select(
                local_day.label("day"),
                func.coalesce(
                    func.sum(
                        case(
                            (Conversation.channel == ConversationChannel.VOICE.value, 1),
                            else_=0,
                        )
                    ),
                    0,
                ).label("calls"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Conversation.channel.in_(
                                    [
                                        ConversationChannel.WEB.value,
                                        ConversationChannel.WHATSAPP.value,
                                    ]
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("chats"),
            )
            .where(
                Conversation.business_id == business_id,
                Conversation.started_at >= utc_start,
                Conversation.started_at < utc_end_excl,
            )
            .group_by(local_day)
            .order_by(local_day.asc())
        )
        rows = (await db.execute(stmt)).all()
        return {
            row.day: {
                "calls": int(row.calls or 0),
                "chats": int(row.chats or 0),
            }
            for row in rows
            if row.day is not None
        }

    async def get_channel_distribution(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        utc_start: datetime,
        utc_end_excl: datetime,
    ) -> Dict[str, int]:
        """Returns tenant-scoped conversation counts grouped by channel (`web`, `whatsapp`, `voice`)."""
        _validate_business_id(business_id)
        stmt = (
            select(
                Conversation.channel.label("channel"),
                func.count(Conversation.id).label("cnt"),
            )
            .where(
                Conversation.business_id == business_id,
                Conversation.started_at >= utc_start,
                Conversation.started_at < utc_end_excl,
            )
            .group_by(Conversation.channel)
        )
        rows = (await db.execute(stmt)).all()
        counts = {
            ConversationChannel.WEB.value: 0,
            ConversationChannel.WHATSAPP.value: 0,
            ConversationChannel.VOICE.value: 0,
        }
        for row in rows:
            if row.channel in counts:
                counts[row.channel] = int(row.cnt or 0)
        return counts

    async def list_daily_lead_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        tz_name: str,
        utc_start: datetime,
        utc_end_excl: datetime,
    ) -> Dict[date, int]:
        """Groups leads created within `[utc_start, utc_end_excl)` by business-local calendar date."""
        _validate_business_id(business_id)
        local_day = func.date(func.timezone(tz_name, Lead.created_at))
        stmt = (
            select(
                local_day.label("day"),
                func.count(Lead.id).label("cnt"),
            )
            .where(
                Lead.business_id == business_id,
                Lead.created_at >= utc_start,
                Lead.created_at < utc_end_excl,
            )
            .group_by(local_day)
            .order_by(local_day.asc())
        )
        rows = (await db.execute(stmt)).all()
        return {
            row.day: int(row.cnt or 0)
            for row in rows
            if row.day is not None
        }

    async def list_daily_booking_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        tz_name: str,
        utc_start: datetime,
        utc_end_excl: datetime,
    ) -> Dict[date, int]:
        """Groups appointments created within `[utc_start, utc_end_excl)` by business-local calendar date."""
        _validate_business_id(business_id)
        local_day = func.date(func.timezone(tz_name, Appointment.created_at))
        stmt = (
            select(
                local_day.label("day"),
                func.count(Appointment.id).label("cnt"),
            )
            .where(
                Appointment.business_id == business_id,
                Appointment.created_at >= utc_start,
                Appointment.created_at < utc_end_excl,
            )
            .group_by(local_day)
            .order_by(local_day.asc())
        )
        rows = (await db.execute(stmt)).all()
        return {
            row.day: int(row.cnt or 0)
            for row in rows
            if row.day is not None
        }

    async def list_user_messages_for_intents(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        utc_start: datetime,
        utc_end_excl: datetime,
        max_rows: int = MAX_INTENT_SCAN_ROWS,
    ) -> List[Tuple[str, datetime]]:
        """Fetches stored user message contents & timestamps strictly for `business_id` inside bounds."""
        _validate_business_id(business_id)
        stmt = (
            select(Message.content, Message.created_at)
            .where(
                Message.business_id == business_id,
                Message.role == MessageRole.USER.value,
                Message.created_at >= utc_start,
                Message.created_at < utc_end_excl,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(max_rows)
        )
        rows = (await db.execute(stmt)).all()
        return [(str(row.content or ""), row.created_at) for row in rows]

    async def list_active_businesses_batch(
        self,
        db: AsyncSession,
        *,
        limit: int = 100,
        offset: int = 0,
        business_ids: Optional[Sequence[uuid.UUID]] = None,
    ) -> List[Business]:
        """Returns deterministic batches of active businesses for scheduled snapshot generation."""
        if business_ids is not None and len(business_ids) == 0:
            return []
        stmt = select(Business).where(Business.is_active.is_(True))
        if business_ids is not None:
            stmt = stmt.where(Business.id.in_(list(business_ids)))
        stmt = (
            stmt.order_by(Business.created_at.asc(), Business.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list((await db.execute(stmt)).scalars().all())


analytics_repository = AnalyticsRepository()
