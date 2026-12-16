"""Tenant-scoped repositories for in-app notifications and generic delivery outbox (Phase 17 Stage 2)."""

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
import uuid

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.notification import (
    Notification,
    NotificationDeliveryOutbox,
    NotificationDeliveryStatus,
    VALID_NOTIFICATION_CHANNELS,
    VALID_NOTIFICATION_EVENT_TYPES,
    VALID_NOTIFICATION_SEVERITIES,
)
from app.repositories.lead_outbox_repository import (
    MAX_OUTBOX_ATTEMPTS,
    OUTBOX_BASE_BACKOFF_SECONDS,
    OUTBOX_MAX_BACKOFF_SECONDS,
    OUTBOX_RECOVERY_BATCH_SIZE,
    OUTBOX_STALE_LOCK_SECONDS,
    compute_outbox_backoff_seconds,
    sanitize_outbox_error,
)


class NotificationRepository:
    """Repository managing tenant-scoped in-app notifications."""

    async def create_idempotent(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        event_type: str,
        severity: str,
        title: str,
        message: str,
        idempotency_key: str,
        link_url: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
    ) -> Tuple[Notification, bool]:
        """Inserts an in-app notification idempotently inside the active transaction."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        if event_type not in VALID_NOTIFICATION_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type '{event_type}'.")
        if severity not in VALID_NOTIFICATION_SEVERITIES:
            raise ValueError(f"Unsupported severity '{severity}'.")

        clean_key = idempotency_key.strip()[:160]
        if not clean_key:
            raise ValueError("idempotency_key is required.")

        stmt = (
            pg_insert(Notification)
            .values(
                business_id=business_id,
                event_type=event_type,
                severity=severity,
                title=title.strip()[:160],
                message=message.strip()[:600],
                link_url=link_url[:255] if link_url else None,
                resource_type=resource_type[:64] if resource_type else None,
                resource_id=resource_id[:128] if resource_id else None,
                idempotency_key=clean_key,
            )
            .on_conflict_do_nothing(
                index_elements=["business_id", "idempotency_key"]
            )
            .returning(Notification.id)
        )
        res = await db.execute(stmt)
        inserted_id = res.scalar_one_or_none()
        created = inserted_id is not None

        fetch_stmt = select(Notification).where(
            Notification.business_id == business_id,
            Notification.idempotency_key == clean_key,
        )
        row = (await db.execute(fetch_stmt)).scalar_one()
        return row, created

    async def count_unread(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> int:
        """Returns unread notification count strictly scoped to `business_id`."""
        stmt = select(func.count(Notification.id)).where(
            Notification.business_id == business_id,
            Notification.is_read == False,  # noqa: E712
        )
        return int((await db.execute(stmt)).scalar_one() or 0)

    async def list_by_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        unread_only: bool = False,
        event_type: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[List[Notification], int, int]:
        """Lists paginated notifications, total matching count, and unread count for `business_id`."""
        filters = [Notification.business_id == business_id]
        if unread_only:
            filters.append(Notification.is_read == False)  # noqa: E712
        if event_type:
            filters.append(Notification.event_type == event_type)

        count_stmt = select(func.count(Notification.id)).where(*filters)
        total = int((await db.execute(count_stmt)).scalar_one() or 0)

        items_stmt = (
            select(Notification)
            .where(*filters)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await db.execute(items_stmt)).scalars().all())
        unread_count = await self.count_unread(db, business_id=business_id)
        return items, total, unread_count

    async def mark_read(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        notification_id: uuid.UUID,
    ) -> Optional[Notification]:
        """Marks a single tenant-owned notification read without cross-tenant leakage."""
        stmt = select(Notification).where(
            Notification.id == notification_id,
            Notification.business_id == business_id,
        )
        notification = (await db.execute(stmt)).scalar_one_or_none()
        if notification is None:
            return None

        if not notification.is_read:
            notification.is_read = True
            notification.read_at = datetime.now(timezone.utc)
            await db.flush()
            await db.refresh(notification)
        return notification

    async def mark_all_read(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> int:
        """Marks all unread notifications for `business_id` as read."""
        now = datetime.now(timezone.utc)
        stmt = (
            update(Notification)
            .where(
                Notification.business_id == business_id,
                Notification.is_read == False,  # noqa: E712
            )
            .values(is_read=True, read_at=now)
        )
        res = await db.execute(stmt)
        await db.flush()
        return int(res.rowcount or 0)


class NotificationDeliveryOutboxRepository:
    """Repository managing durable Email/SMS delivery outbox jobs with concurrency claims."""

    async def create_idempotent(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        notification_id: Optional[uuid.UUID],
        event_type: str,
        channel: str,
        title: str,
        message: str,
        idempotency_key: str,
        link_url: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        next_attempt_at: Optional[datetime] = None,
    ) -> Tuple[NotificationDeliveryOutbox, bool]:
        """Creates an Email/SMS delivery outbox entry idempotently inside the active transaction."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        if event_type not in VALID_NOTIFICATION_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type '{event_type}'.")
        if channel not in VALID_NOTIFICATION_CHANNELS:
            raise ValueError(f"Unsupported delivery channel '{channel}'.")

        clean_key = idempotency_key.strip()[:160]
        if not clean_key:
            raise ValueError("idempotency_key is required.")

        now = datetime.now(timezone.utc)
        stmt = (
            pg_insert(NotificationDeliveryOutbox)
            .values(
                business_id=business_id,
                notification_id=notification_id,
                event_type=event_type,
                channel=channel,
                title=title.strip()[:160],
                message=message.strip()[:600],
                link_url=link_url[:255] if link_url else None,
                resource_type=resource_type[:64] if resource_type else None,
                resource_id=resource_id[:128] if resource_id else None,
                idempotency_key=clean_key,
                status=NotificationDeliveryStatus.PENDING.value,
                attempts=0,
                next_attempt_at=next_attempt_at or now,
            )
            .on_conflict_do_nothing(
                index_elements=["business_id", "channel", "idempotency_key"]
            )
            .returning(NotificationDeliveryOutbox.id)
        )
        res = await db.execute(stmt)
        inserted_id = res.scalar_one_or_none()
        created = inserted_id is not None

        fetch_stmt = select(NotificationDeliveryOutbox).where(
            NotificationDeliveryOutbox.business_id == business_id,
            NotificationDeliveryOutbox.channel == channel,
            NotificationDeliveryOutbox.idempotency_key == clean_key,
        )
        row = (await db.execute(fetch_stmt)).scalar_one()
        return row, created

    async def fail_stale_exhausted_events(
        self,
        db: AsyncSession,
        *,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> int:
        """Marks stale locked rows that already hit `max_attempts` as permanently failed."""
        current_now = now or datetime.now(timezone.utc)
        stale_cutoff = current_now - timedelta(seconds=stale_lock_seconds)
        stmt = (
            update(NotificationDeliveryOutbox)
            .where(
                NotificationDeliveryOutbox.status == NotificationDeliveryStatus.PROCESSING.value,
                NotificationDeliveryOutbox.locked_at.is_not(None),
                NotificationDeliveryOutbox.locked_at <= stale_cutoff,
                NotificationDeliveryOutbox.attempts >= max_attempts,
            )
            .values(
                status=NotificationDeliveryStatus.PERMANENTLY_FAILED.value,
                locked_at=None,
                processed_at=current_now,
                last_error="Worker crashed repeatedly and exhausted maximum delivery attempts.",
                updated_at=current_now,
            )
        )
        res = await db.execute(stmt)
        await db.flush()
        return int(res.rowcount or 0)

    async def claim_by_id(
        self,
        db: AsyncSession,
        *,
        outbox_id: uuid.UUID,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> Tuple[Optional[NotificationDeliveryOutbox], Optional[str]]:
        """Atomically claims one due delivery outbox row using `FOR UPDATE SKIP LOCKED`."""
        current_now = now or datetime.now(timezone.utc)
        stale_cutoff = current_now - timedelta(seconds=stale_lock_seconds)

        claim_stmt = (
            select(NotificationDeliveryOutbox)
            .where(
                NotificationDeliveryOutbox.id == outbox_id,
                NotificationDeliveryOutbox.attempts < max_attempts,
                or_(
                    and_(
                        NotificationDeliveryOutbox.status == NotificationDeliveryStatus.PENDING.value,
                        NotificationDeliveryOutbox.next_attempt_at <= current_now,
                    ),
                    and_(
                        NotificationDeliveryOutbox.status == NotificationDeliveryStatus.PROCESSING.value,
                        NotificationDeliveryOutbox.locked_at.is_not(None),
                        NotificationDeliveryOutbox.locked_at <= stale_cutoff,
                    ),
                ),
            )
            .with_for_update(skip_locked=True)
        )
        row = (await db.execute(claim_stmt)).scalar_one_or_none()
        if row is not None:
            row.status = NotificationDeliveryStatus.PROCESSING.value
            row.attempts = int(row.attempts) + 1
            row.locked_at = current_now
            row.updated_at = current_now
            await db.flush()
            return row, None

        existing_status = (
            await db.execute(
                select(NotificationDeliveryOutbox.status).where(
                    NotificationDeliveryOutbox.id == outbox_id
                )
            )
        ).scalar_one_or_none()
        return None, existing_status

    async def claim_pending_batch(
        self,
        db: AsyncSession,
        *,
        batch_size: int = OUTBOX_RECOVERY_BATCH_SIZE,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
        now: Optional[datetime] = None,
    ) -> List[NotificationDeliveryOutbox]:
        """Atomically claims up to `batch_size` due or stale-processing delivery rows."""
        current_now = now or datetime.now(timezone.utc)
        stale_cutoff = current_now - timedelta(seconds=stale_lock_seconds)

        await self.fail_stale_exhausted_events(
            db,
            max_attempts=max_attempts,
            stale_lock_seconds=stale_lock_seconds,
            now=current_now,
        )

        stmt = (
            select(NotificationDeliveryOutbox)
            .where(
                NotificationDeliveryOutbox.attempts < max_attempts,
                or_(
                    and_(
                        NotificationDeliveryOutbox.status == NotificationDeliveryStatus.PENDING.value,
                        NotificationDeliveryOutbox.next_attempt_at <= current_now,
                    ),
                    and_(
                        NotificationDeliveryOutbox.status == NotificationDeliveryStatus.PROCESSING.value,
                        NotificationDeliveryOutbox.locked_at.is_not(None),
                        NotificationDeliveryOutbox.locked_at <= stale_cutoff,
                    ),
                ),
            )
            .order_by(NotificationDeliveryOutbox.next_attempt_at.asc(), NotificationDeliveryOutbox.created_at.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        rows = list((await db.execute(stmt)).scalars().all())
        for row in rows:
            row.status = NotificationDeliveryStatus.PROCESSING.value
            row.attempts = int(row.attempts) + 1
            row.locked_at = current_now
            row.updated_at = current_now
        await db.flush()
        return rows

    async def mark_completed(
        self,
        db: AsyncSession,
        *,
        outbox_id: uuid.UUID,
        business_id: uuid.UUID,
        now: Optional[datetime] = None,
    ) -> Optional[NotificationDeliveryOutbox]:
        """Marks an outbox row completed strictly within `business_id` scope."""
        current_now = now or datetime.now(timezone.utc)
        stmt = select(NotificationDeliveryOutbox).where(
            NotificationDeliveryOutbox.id == outbox_id,
            NotificationDeliveryOutbox.business_id == business_id,
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        row.status = NotificationDeliveryStatus.COMPLETED.value
        row.locked_at = None
        row.processed_at = current_now
        row.last_error = None
        row.updated_at = current_now
        await db.flush()
        return row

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
    ) -> Optional[NotificationDeliveryOutbox]:
        """Schedules bounded backoff retry or moves permanently failed delivery out of queue."""
        current_now = now or datetime.now(timezone.utc)
        stmt = select(NotificationDeliveryOutbox).where(
            NotificationDeliveryOutbox.id == outbox_id,
            NotificationDeliveryOutbox.business_id == business_id,
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        sanitized_err = sanitize_outbox_error(error_summary)
        row.locked_at = None
        row.last_error = sanitized_err
        row.updated_at = current_now

        if permanent or int(attempts) >= max_attempts:
            row.status = NotificationDeliveryStatus.PERMANENTLY_FAILED.value
            row.processed_at = current_now
        else:
            delay = compute_outbox_backoff_seconds(
                attempts,
                base_seconds=base_backoff_seconds,
                max_seconds=max_backoff_seconds,
            )
            row.status = NotificationDeliveryStatus.PENDING.value
            row.next_attempt_at = current_now + timedelta(seconds=delay)

        await db.flush()
        return row


notification_repository = NotificationRepository()
notification_delivery_outbox_repository = NotificationDeliveryOutboxRepository()
