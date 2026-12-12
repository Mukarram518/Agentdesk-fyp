"""Atomic webhook event deduplication repository (Phase 11 Stage 1)."""

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
import uuid

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.webhook_event import (
    VALID_WEBHOOK_EVENT_STATUSES,
    WebhookEvent,
    WebhookEventStatus,
)

WHATSAPP_RECOVERY_BATCH_SIZE: int = 20
WHATSAPP_RECOVERY_STALE_SECONDS: int = 30
WHATSAPP_RECOVERY_COOLDOWN_SECONDS: int = 60


def sanitize_webhook_error_code(error_code: Optional[str]) -> Optional[str]:
    """Truncates and cleans webhook error codes so zero secrets/PII reach persistence."""
    if error_code is None:
        return None
    cleaned = " ".join(str(error_code).splitlines()).strip()
    return cleaned[:100] if cleaned else None


class WebhookEventRepository:
    """Repository providing atomic webhook deduplication and status tracking."""

    async def record_if_new(
        self,
        db: AsyncSession,
        *,
        provider: str,
        external_event_id: str,
        event_type: str,
        business_id: Optional[uuid.UUID] = None,
        status: str = WebhookEventStatus.RECEIVED.value,
    ) -> Tuple[WebhookEvent, bool]:
        """Atomically insert a webhook event or return existing record on duplicate.

        Uses PostgreSQL ``INSERT ... ON CONFLICT DO NOTHING`` so concurrent
        duplicate deliveries never poison the caller's transaction.

        Returns:
            ``(event, created)`` where ``created`` is ``True`` only for the first
            caller that inserts `(provider, external_event_id)`.
        """
        if not isinstance(provider, str) or not provider.strip():
            raise ValueError("provider must be a non-empty string.")
        if not isinstance(external_event_id, str) or not external_event_id.strip():
            raise ValueError("external_event_id must be a non-empty string.")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("event_type must be a non-empty string.")
        if status not in VALID_WEBHOOK_EVENT_STATUSES:
            raise ValueError(f"Unsupported webhook event status '{status}'.")

        clean_provider = provider.strip().lower()
        clean_event_id = external_event_id.strip()
        clean_event_type = event_type.strip()

        stmt = (
            pg_insert(WebhookEvent)
            .values(
                provider=clean_provider,
                external_event_id=clean_event_id,
                event_type=clean_event_type,
                business_id=business_id,
                status=status,
            )
            .on_conflict_do_nothing(
                constraint="uq_webhook_events_provider_external_event_id"
            )
            .returning(WebhookEvent.id)
        )
        inserted_id = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()

        existing = await self.get_by_provider_event_id(
            db,
            provider=clean_provider,
            external_event_id=clean_event_id,
        )
        assert existing is not None
        return existing, (inserted_id is not None)

    async def get_by_id(
        self,
        db: AsyncSession,
        *,
        event_id: uuid.UUID,
        business_id: uuid.UUID,
    ) -> Optional[WebhookEvent]:
        """Fetch a webhook event strictly scoped to `(event_id, business_id)`."""
        stmt = select(WebhookEvent).where(
            WebhookEvent.id == event_id,
            WebhookEvent.business_id == business_id,
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_by_provider_event_id(
        self,
        db: AsyncSession,
        *,
        provider: str,
        external_event_id: str,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[WebhookEvent]:
        """Fetch a webhook event by `(provider, external_event_id)` with optional tenant scope."""
        if not provider or not external_event_id:
            return None
        stmt = select(WebhookEvent).where(
            WebhookEvent.provider == provider.strip().lower(),
            WebhookEvent.external_event_id == external_event_id.strip(),
        )
        if business_id is not None:
            stmt = stmt.where(WebhookEvent.business_id == business_id)
        return (await db.execute(stmt)).scalar_one_or_none()

    async def mark_status(
        self,
        db: AsyncSession,
        *,
        event_id: uuid.UUID,
        status: str,
        business_id: Optional[uuid.UUID] = None,
        error_code: Optional[str] = None,
    ) -> Optional[WebhookEvent]:
        """Update webhook processing status (optionally scoped by `business_id`)."""
        if status not in VALID_WEBHOOK_EVENT_STATUSES:
            raise ValueError(f"Unsupported webhook event status '{status}'.")

        stmt = select(WebhookEvent).where(WebhookEvent.id == event_id)
        if business_id is not None:
            stmt = stmt.where(WebhookEvent.business_id == business_id)
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None:
            return None

        row.status = status
        row.error_code = sanitize_webhook_error_code(error_code)
        if status in (
            WebhookEventStatus.PROCESSED.value,
            WebhookEventStatus.IGNORED.value,
            WebhookEventStatus.FAILED.value,
        ):
            row.processed_at = datetime.now(timezone.utc)
        await db.flush()
        await db.refresh(row)
        return row

    async def record_transient_retry(
        self,
        db: AsyncSession,
        *,
        event_id: uuid.UUID,
        business_id: uuid.UUID,
        error_code: Optional[str] = None,
        attempt_at: Optional[datetime] = None,
    ) -> Optional[WebhookEvent]:
        """Record transient retry metadata while keeping `status='received'` recoverable."""
        stmt = select(WebhookEvent).where(
            WebhookEvent.id == event_id,
            WebhookEvent.business_id == business_id,
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        if row is None or row.status != WebhookEventStatus.RECEIVED.value:
            return row

        row.error_code = sanitize_webhook_error_code(error_code)
        row.processed_at = attempt_at or datetime.now(timezone.utc)
        await db.flush()
        await db.refresh(row)
        return row

    async def list_stale_pending_whatsapp_events(
        self,
        db: AsyncSession,
        *,
        now: Optional[datetime] = None,
        stale_after_seconds: int = WHATSAPP_RECOVERY_STALE_SECONDS,
        retry_cooldown_seconds: int = WHATSAPP_RECOVERY_COOLDOWN_SECONDS,
        batch_size: int = WHATSAPP_RECOVERY_BATCH_SIZE,
    ) -> List[WebhookEvent]:
        """Return bounded stale `received` inbound WhatsApp events eligible for recovery."""
        reference_now = now or datetime.now(timezone.utc)
        stale_before = reference_now - timedelta(seconds=max(0, stale_after_seconds))
        cooldown_before = reference_now - timedelta(seconds=max(0, retry_cooldown_seconds))
        effective_limit = max(1, min(int(batch_size), 100))

        stmt = (
            select(WebhookEvent)
            .where(
                WebhookEvent.provider == "whatsapp",
                WebhookEvent.event_type.in_(("inbound_message", "unsupported_message")),
                WebhookEvent.business_id.is_not(None),
                WebhookEvent.status == WebhookEventStatus.RECEIVED.value,
                WebhookEvent.created_at <= stale_before,
                or_(
                    WebhookEvent.processed_at.is_(None),
                    WebhookEvent.processed_at <= cooldown_before,
                ),
            )
            .order_by(WebhookEvent.created_at.asc(), WebhookEvent.id.asc())
            .limit(effective_limit)
        )
        return list((await db.execute(stmt)).scalars().all())


webhook_event_repository = WebhookEventRepository()
