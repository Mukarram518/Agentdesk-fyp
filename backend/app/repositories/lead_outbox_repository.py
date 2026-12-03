"""Tenant-scoped repository for transactional LeadNotificationOutbox persistence & claims."""

from datetime import datetime, timedelta, timezone
from typing import List, Optional
import uuid

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.lead import Lead
from app.models.lead_notification_outbox import (
    LeadNotificationOutbox,
    OutboxEventType,
    OutboxStatus,
    VALID_OUTBOX_EVENT_TYPES,
)

MAX_OUTBOX_ATTEMPTS = 5
OUTBOX_BASE_BACKOFF_SECONDS = 30
OUTBOX_MAX_BACKOFF_SECONDS = 900
OUTBOX_STALE_LOCK_SECONDS = 120
OUTBOX_RECOVERY_BATCH_SIZE = 20


def compute_outbox_backoff_seconds(
    attempt_number: int,
    *,
    base_seconds: int = OUTBOX_BASE_BACKOFF_SECONDS,
    max_seconds: int = OUTBOX_MAX_BACKOFF_SECONDS,
) -> int:
    """Computes bounded exponential backoff delay in seconds for failed attempts."""
    exponent = max(0, int(attempt_number) - 1)
    delay = base_seconds * (2 ** exponent)
    return min(max_seconds, delay)


def sanitize_outbox_error(reason: Optional[str]) -> Optional[str]:
    """Truncates and cleans outbox error labels so zero PII or secrets reach storage."""
    if not reason:
        return None
    cleaned = " ".join(str(reason).splitlines()).strip()
    return cleaned[:240] if cleaned else None


class LeadNotificationOutboxRepository:
    """Repository managing transactional outbox events with safe concurrency claims."""

    async def create_event(
        self,
        db: AsyncSession,
        *,
        lead_id: uuid.UUID,
        business_id: uuid.UUID,
        event_type: str = OutboxEventType.LEAD_CREATED.value,
        next_attempt_at: Optional[datetime] = None,
    ) -> LeadNotificationOutbox:
        """Creates and flushes a pending outbox row inside the caller's active transaction."""
        if not lead_id or not isinstance(lead_id, uuid.UUID):
            raise ValueError("A valid lead_id UUID is required.")
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        if event_type not in VALID_OUTBOX_EVENT_TYPES:
            raise ValueError(f"Unsupported outbox event_type '{event_type}'.")

        now = datetime.now(timezone.utc)
        event = LeadNotificationOutbox(
            lead_id=lead_id,
            business_id=business_id,
            event_type=event_type,
            status=OutboxStatus.PENDING.value,
            attempts=0,
            next_attempt_at=next_attempt_at or now,
        )
        db.add(event)
        await db.flush()
        return event

    async def get_by_lead_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        lead_id: uuid.UUID,
        event_type: str = OutboxEventType.LEAD_CREATED.value,
    ) -> Optional[LeadNotificationOutbox]:
        """Fetches an outbox entry strictly scoped to `(business_id, lead_id)`."""
        stmt = select(LeadNotificationOutbox).where(
            LeadNotificationOutbox.business_id == business_id,
            LeadNotificationOutbox.lead_id == lead_id,
            LeadNotificationOutbox.event_type == event_type,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def fail_stale_exhausted_events(
        self,
        db: AsyncSession,
        *,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> int:
        """Moves stale `processing` events that already exhausted retries to `permanently_failed`."""
        ts = now or datetime.now(timezone.utc)
        stale_cutoff = ts - timedelta(seconds=stale_lock_seconds)
        stmt = (
            update(LeadNotificationOutbox)
            .where(
                LeadNotificationOutbox.status == OutboxStatus.PROCESSING.value,
                LeadNotificationOutbox.attempts >= max_attempts,
                or_(
                    LeadNotificationOutbox.locked_at.is_(None),
                    LeadNotificationOutbox.locked_at <= stale_cutoff,
                ),
            )
            .values(
                status=OutboxStatus.PERMANENTLY_FAILED.value,
                locked_at=None,
                processed_at=ts,
                last_error="Worker execution timed out or crashed after reaching max attempts.",
                updated_at=ts,
            )
        )
        result = await db.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    async def claim_due_events(
        self,
        db: AsyncSession,
        *,
        batch_size: int = OUTBOX_RECOVERY_BATCH_SIZE,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> List[LeadNotificationOutbox]:
        """Atomically claims a bounded batch of due pending or stale processing outbox events.

        Uses `FOR UPDATE SKIP LOCKED` so concurrent workers never claim the same event.
        Does NOT commit; caller closes/commits transaction before running external email I/O.
        """
        ts = now or datetime.now(timezone.utc)
        stale_cutoff = ts - timedelta(seconds=stale_lock_seconds)

        await self.fail_stale_exhausted_events(
            db,
            max_attempts=max_attempts,
            stale_lock_seconds=stale_lock_seconds,
            now=ts,
        )

        due_pending = and_(
            LeadNotificationOutbox.status == OutboxStatus.PENDING.value,
            LeadNotificationOutbox.next_attempt_at <= ts,
            LeadNotificationOutbox.attempts < max_attempts,
        )
        stale_processing = and_(
            LeadNotificationOutbox.status == OutboxStatus.PROCESSING.value,
            LeadNotificationOutbox.attempts < max_attempts,
            or_(
                LeadNotificationOutbox.locked_at.is_(None),
                LeadNotificationOutbox.locked_at <= stale_cutoff,
            ),
        )

        stmt = (
            select(LeadNotificationOutbox)
            .where(or_(due_pending, stale_processing))
            .order_by(LeadNotificationOutbox.created_at.asc(), LeadNotificationOutbox.id.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        events = list((await db.execute(stmt)).scalars().all())
        for event in events:
            event.status = OutboxStatus.PROCESSING.value
            event.attempts = int(event.attempts) + 1
            event.locked_at = ts
            event.updated_at = ts

        if events:
            await db.flush()
        return events

    async def claim_event_for_lead(
        self,
        db: AsyncSession,
        *,
        lead_id: uuid.UUID,
        event_type: str = OutboxEventType.LEAD_CREATED.value,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> tuple[Optional[LeadNotificationOutbox], Optional[str]]:
        """Atomically claims a single lead's outbox row for fast-path ARQ delivery.

        Returns `(claimed_event, current_status)` so the caller distinguishes
        missing outbox row (`(None, None)`), already completed (`(None, 'completed')`),
        actively held by another worker (`(None, 'processing')`), or claimed (`(event, 'processing')`).
        """
        ts = now or datetime.now(timezone.utc)
        stale_cutoff = ts - timedelta(seconds=stale_lock_seconds)

        stmt = (
            select(LeadNotificationOutbox)
            .where(
                LeadNotificationOutbox.lead_id == lead_id,
                LeadNotificationOutbox.event_type == event_type,
            )
            .with_for_update(skip_locked=True)
        )
        event = (await db.execute(stmt)).scalar_one_or_none()
        if event is None:
            # Distinguish locked row (skipped by SKIP LOCKED) vs nonexistent row
            existing_status = (
                await db.execute(
                    select(LeadNotificationOutbox.status).where(
                        LeadNotificationOutbox.lead_id == lead_id,
                        LeadNotificationOutbox.event_type == event_type,
                    )
                )
            ).scalar_one_or_none()
            return None, existing_status

        if event.status in (
            OutboxStatus.COMPLETED.value,
            OutboxStatus.PERMANENTLY_FAILED.value,
        ):
            return None, event.status

        if event.status == OutboxStatus.PROCESSING.value:
            is_stale = event.locked_at is None or event.locked_at <= stale_cutoff
            if not is_stale:
                return None, OutboxStatus.PROCESSING.value

        if int(event.attempts) >= max_attempts:
            event.status = OutboxStatus.PERMANENTLY_FAILED.value
            event.locked_at = None
            event.processed_at = ts
            event.last_error = "Exhausted maximum retry attempts."
            event.updated_at = ts
            await db.flush()
            return None, OutboxStatus.PERMANENTLY_FAILED.value

        event.status = OutboxStatus.PROCESSING.value
        event.attempts = int(event.attempts) + 1
        event.locked_at = ts
        event.updated_at = ts
        await db.flush()
        return event, OutboxStatus.PROCESSING.value

    async def mark_completed_and_stamp_lead(
        self,
        db: AsyncSession,
        *,
        outbox_id: uuid.UUID,
        lead_id: uuid.UUID,
        business_id: uuid.UUID,
        now: Optional[datetime] = None,
    ) -> Optional[datetime]:
        """Marks the outbox row completed and stamps `Lead.notified_at` in one transaction."""
        ts = now or datetime.now(timezone.utc)
        await db.execute(
            update(LeadNotificationOutbox)
            .where(
                LeadNotificationOutbox.id == outbox_id,
                LeadNotificationOutbox.lead_id == lead_id,
                LeadNotificationOutbox.business_id == business_id,
            )
            .values(
                status=OutboxStatus.COMPLETED.value,
                locked_at=None,
                processed_at=ts,
                last_error=None,
                updated_at=ts,
            )
        )

        lead_stmt = (
            update(Lead)
            .where(
                Lead.id == lead_id,
                Lead.business_id == business_id,
                Lead.notified_at.is_(None),
            )
            .values(
                notified_at=ts,
                updated_at=ts,
            )
            .returning(Lead.notified_at)
        )
        notified_ts = (await db.execute(lead_stmt)).scalar_one_or_none()
        if notified_ts is None:
            notified_ts = (
                await db.execute(
                    select(Lead.notified_at).where(
                        Lead.id == lead_id,
                        Lead.business_id == business_id,
                    )
                )
            ).scalar_one_or_none()
        return notified_ts

    async def mark_retry_or_failed(
        self,
        db: AsyncSession,
        *,
        outbox_id: uuid.UUID,
        business_id: uuid.UUID,
        attempts: int,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        error_summary: Optional[str] = None,
        permanent: bool = False,
        base_backoff_seconds: int = OUTBOX_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: int = OUTBOX_MAX_BACKOFF_SECONDS,
        now: Optional[datetime] = None,
    ) -> Optional[LeadNotificationOutbox]:
        """Transitions a failed attempt to exponential-backoff `pending` or `permanently_failed`."""
        ts = now or datetime.now(timezone.utc)
        safe_err = sanitize_outbox_error(error_summary)
        exhausted = permanent or int(attempts) >= max_attempts

        if exhausted:
            values = {
                "status": OutboxStatus.PERMANENTLY_FAILED.value,
                "locked_at": None,
                "processed_at": ts,
                "last_error": safe_err or "Permanent delivery failure or max retries exhausted.",
                "updated_at": ts,
            }
        else:
            delay_seconds = compute_outbox_backoff_seconds(
                attempts,
                base_seconds=base_backoff_seconds,
                max_seconds=max_backoff_seconds,
            )
            values = {
                "status": OutboxStatus.PENDING.value,
                "locked_at": None,
                "next_attempt_at": ts + timedelta(seconds=delay_seconds),
                "last_error": safe_err or "Transient delivery error; scheduled for retry.",
                "updated_at": ts,
            }

        stmt = (
            update(LeadNotificationOutbox)
            .where(
                LeadNotificationOutbox.id == outbox_id,
                LeadNotificationOutbox.business_id == business_id,
            )
            .values(**values)
            .returning(LeadNotificationOutbox)
        )
        return (await db.execute(stmt)).scalar_one_or_none()


lead_outbox_repository = LeadNotificationOutboxRepository()
