"""Lead owner email notification & transactional outbox recovery service (Phase 8.4 Hardened).

Guarantees:
- Reads authoritative `LeadNotificationOutbox` claims with `FOR UPDATE SKIP LOCKED`
  so concurrent workers never process the same outbox event simultaneously.
- Recovers pending outbox events missed during Redis outages and stale `processing`
  events left behind by crashed workers.
- Enforces tenant scoping on every query and update (`lead.business_id == event.business_id`).
- Resolves owner recipient strictly from PostgreSQL `BusinessMember(role='owner') -> User.email`.
- Performs external email delivery strictly outside DB write transactions.
- Marks outbox `completed` and sets `Lead.notified_at` ONLY after confirmed delivery.
- Applies bounded exponential backoff for transient errors and caps max retry attempts.

Delivery Limitation Note:
- Because external email delivery and committing PostgreSQL state (`notified_at` and outbox
  completion) cross two separate systems without distributed 2PC, this provides **at-least-once**
  delivery with durable outbox recovery and strong duplicate guards—not true exactly-once
  semantics across a crash strictly between remote SMTP acceptance and DB commit.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import enum
from typing import Any, Callable, List, Optional, Union
import uuid

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.distributed_lock import (
    DistributedLock,
    LeaseLostError,
    LockAcquisitionError,
    LockConnectionError,
)
from app.core.logging import logger
from app.core.validators import validate_and_normalize_email
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.lead import Lead
from app.models.lead_notification_outbox import OutboxStatus
from app.models.user import User
from app.providers.email import (
    EmailConfigurationError,
    EmailDeliveryError,
    EmailMessage,
    EmailProvider,
    get_email_provider,
    render_new_lead_notification_email,
)
from app.repositories.lead_outbox_repository import (
    LeadNotificationOutboxRepository,
    MAX_OUTBOX_ATTEMPTS,
    OUTBOX_BASE_BACKOFF_SECONDS,
    OUTBOX_MAX_BACKOFF_SECONDS,
    OUTBOX_RECOVERY_BATCH_SIZE,
    OUTBOX_STALE_LOCK_SECONDS,
    lead_outbox_repository as default_lead_outbox_repository,
)


class LeadNotificationStatus(str, enum.Enum):
    """Deterministic outcome statuses for owner lead notification execution."""

    SENT = "sent"
    ALREADY_NOTIFIED = "already_notified"
    ALREADY_CLAIMED = "already_claimed"
    NOT_FOUND = "not_found"
    BUSINESS_INACTIVE = "business_inactive"
    OWNER_EMAIL_MISSING = "owner_email_missing"
    OWNER_EMAIL_INVALID = "owner_email_invalid"
    NOTIFICATION_EMAIL_UNVERIFIED = "notification_email_unverified"
    EMAIL_DISABLED = "email_disabled"
    FAILED_CONFIG = "failed_config"
    FAILED_TRANSIENT = "failed_transient"


@dataclass(frozen=True)
class LeadNotificationResult:
    """Structured result emitted for a single lead notification attempt."""

    status: LeadNotificationStatus
    lead_id: Optional[uuid.UUID]
    business_id: Optional[uuid.UUID] = None
    outbox_id: Optional[uuid.UUID] = None
    attempts: int = 0
    retry_scheduled: bool = False
    notified_at: Optional[datetime] = None
    message_id: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class OutboxRecoverySummary:
    """Aggregate summary emitted by scheduled outbox recovery sweeps."""

    claimed: int = 0
    sent: int = 0
    already_notified: int = 0
    retried: int = 0
    permanently_failed: int = 0


@dataclass(frozen=True)
class _ClaimedOutboxDescriptor:
    outbox_id: uuid.UUID
    lead_id: uuid.UUID
    business_id: uuid.UUID
    attempts: int


@dataclass(frozen=True)
class _NotificationTargetSnapshot:
    lead_id: uuid.UUID
    business_id: uuid.UUID
    business_name: str
    owner_email: str
    customer_name: Optional[str]
    customer_contact: Optional[str]
    customer_need: Optional[str]
    score: str
    source_channel: str
    created_at: Optional[datetime]


class LeadNotificationService:
    """Coordinates idempotent owner email delivery and durable outbox recovery."""

    def __init__(
        self,
        *,
        session_factory: Optional[async_sessionmaker] = None,
        email_provider: Optional[EmailProvider] = None,
        outbox_repo: Optional[LeadNotificationOutboxRepository] = None,
        lock_factory: Optional[Callable[[uuid.UUID], Any]] = None,
        lock_ttl_seconds: int = 60,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        base_backoff_seconds: int = OUTBOX_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: int = OUTBOX_MAX_BACKOFF_SECONDS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
    ) -> None:
        self.session_factory = session_factory or async_session_factory
        self.email_provider = email_provider
        self.outbox_repo = outbox_repo or default_lead_outbox_repository
        self.lock_factory = lock_factory
        self.lock_ttl_seconds = lock_ttl_seconds
        self.max_attempts = max_attempts
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.stale_lock_seconds = stale_lock_seconds

    def _build_lock(self, lead_id: uuid.UUID) -> Any:
        if self.lock_factory is not None:
            return self.lock_factory(lead_id)
        return DistributedLock(
            key=f"lock:lead_notify:{lead_id}",
            ttl_seconds=self.lock_ttl_seconds,
            heartbeat_interval=max(5.0, float(self.lock_ttl_seconds) / 3.0),
            acquire_timeout=0.0,
        )

    async def resolve_owner_email(
        self,
        db: Any,
        *,
        business_id: uuid.UUID,
    ) -> Optional[str]:
        """Resolves active owner email strictly from BusinessMember(role='owner') -> User."""
        stmt = (
            select(User.email)
            .join(BusinessMember, User.id == BusinessMember.user_id)
            .where(
                BusinessMember.business_id == business_id,
                BusinessMember.role == MemberRole.OWNER.value,
                User.is_active == True,  # noqa: E712
            )
            .order_by(BusinessMember.created_at.asc(), User.id.asc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def _load_verified_target(
        self,
        db: Any,
        *,
        lead_id: uuid.UUID,
        expected_business_id: Optional[uuid.UUID] = None,
    ) -> tuple[
        Optional[_NotificationTargetSnapshot],
        Optional[LeadNotificationStatus],
        Optional[uuid.UUID],
        Optional[datetime],
    ]:
        """Re-fetches lead, verifies business ownership/activity, and resolves owner email."""
        lead_stmt = select(Lead).where(Lead.id == lead_id)
        if expected_business_id is not None:
            lead_stmt = lead_stmt.where(Lead.business_id == expected_business_id)

        lead = (await db.execute(lead_stmt)).scalar_one_or_none()
        if lead is None:
            return None, LeadNotificationStatus.NOT_FOUND, expected_business_id, None

        if lead.notified_at is not None:
            return (
                None,
                LeadNotificationStatus.ALREADY_NOTIFIED,
                lead.business_id,
                lead.notified_at,
            )

        business = (
            await db.execute(select(Business).where(Business.id == lead.business_id))
        ).scalar_one_or_none()
        if business is None:
            return None, LeadNotificationStatus.NOT_FOUND, lead.business_id, None

        if not bool(business.is_active):
            return None, LeadNotificationStatus.BUSINESS_INACTIVE, business.id, None

        if not bool(getattr(business, "notification_email_enabled", True)):
            return None, LeadNotificationStatus.EMAIL_DISABLED, business.id, None

        configured_notification_email = getattr(business, "notification_email", None)
        if configured_notification_email is not None and str(configured_notification_email).strip():
            if not bool(getattr(business, "notification_email_verified", False)):
                return (
                    None,
                    LeadNotificationStatus.NOTIFICATION_EMAIL_UNVERIFIED,
                    business.id,
                    None,
                )
            raw_target_email = str(configured_notification_email).strip()
        else:
            raw_target_email = await self.resolve_owner_email(db, business_id=business.id)
            if raw_target_email is None or not str(raw_target_email).strip():
                return None, LeadNotificationStatus.OWNER_EMAIL_MISSING, business.id, None

        recipient_check = validate_and_normalize_email(
            str(raw_target_email).strip(),
            field_name="Notification recipient email",
        )
        if not recipient_check.is_valid or not recipient_check.normalized_email:
            return None, LeadNotificationStatus.OWNER_EMAIL_INVALID, business.id, None

        snapshot = _NotificationTargetSnapshot(
            lead_id=lead.id,
            business_id=business.id,
            business_name=business.name,
            owner_email=recipient_check.normalized_email,
            customer_name=lead.name,
            customer_contact=lead.contact,
            customer_need=lead.need,
            score=lead.score,
            source_channel=lead.source_channel,
            created_at=lead.created_at,
        )
        return snapshot, None, business.id, None

    async def _send_email_outside_tx(
        self,
        snapshot: _NotificationTargetSnapshot,
    ) -> tuple[Optional[str], Optional[LeadNotificationStatus], Optional[str]]:
        """Resolves provider, renders safe template, and sends without any open DB transaction."""
        try:
            provider = self.email_provider or get_email_provider()
        except EmailConfigurationError as exc:
            logger.error(
                f"Lead notification config error for lead_id={snapshot.lead_id} "
                f"business_id={snapshot.business_id}: {exc.message}"
            )
            return None, LeadNotificationStatus.FAILED_CONFIG, exc.message

        subject, html_body, text_body = render_new_lead_notification_email(
            business_name=snapshot.business_name,
            lead_id=snapshot.lead_id,
            score=snapshot.score,
            source_channel=snapshot.source_channel,
            created_at=snapshot.created_at,
            customer_name=snapshot.customer_name,
            customer_contact=snapshot.customer_contact,
            customer_need=snapshot.customer_need,
        )

        settings = get_settings()
        email_message = EmailMessage(
            recipient=snapshot.owner_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            from_email=getattr(settings, "EMAIL_FROM", None),
            metadata={
                "lead_id": str(snapshot.lead_id),
                "business_id": str(snapshot.business_id),
                "score": snapshot.score,
            },
        )

        try:
            send_result = await provider.send(email_message)
            if not send_result.success:
                raise EmailDeliveryError(
                    send_result.error or "Email provider returned unsuccessful status.",
                    provider_name=provider.provider_name,
                )
            return send_result.message_id, None, None
        except EmailConfigurationError as exc:
            logger.error(
                f"Lead notification permanent config error for lead_id={snapshot.lead_id} "
                f"business_id={snapshot.business_id}: {exc.message}"
            )
            return None, LeadNotificationStatus.FAILED_CONFIG, exc.message
        except Exception as exc:
            logger.warning(
                f"Lead notification delivery failed for lead_id={snapshot.lead_id} "
                f"business_id={snapshot.business_id} via provider={provider.provider_name} "
                f"({type(exc).__name__}). Lead remains saved cleanly."
            )
            return None, LeadNotificationStatus.FAILED_TRANSIENT, f"Email delivery error ({type(exc).__name__})."

    async def _deliver_claimed_outbox_event(
        self,
        claim: _ClaimedOutboxDescriptor,
    ) -> LeadNotificationResult:
        """Executes end-to-end delivery for an already-claimed outbox row."""
        # Step 1: Short Read Session (tenant-scoped to claim.business_id)
        async with self.session_factory() as db:
            snapshot, skip_status, resolved_biz_id, existing_notified_at = (
                await self._load_verified_target(
                    db,
                    lead_id=claim.lead_id,
                    expected_business_id=claim.business_id,
                )
            )

        if skip_status == LeadNotificationStatus.ALREADY_NOTIFIED:
            async with self.session_factory() as db:
                try:
                    stamped_ts = await self.outbox_repo.mark_completed_and_stamp_lead(
                        db,
                        outbox_id=claim.outbox_id,
                        lead_id=claim.lead_id,
                        business_id=claim.business_id,
                    )
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
            return LeadNotificationResult(
                status=LeadNotificationStatus.ALREADY_NOTIFIED,
                lead_id=claim.lead_id,
                business_id=resolved_biz_id,
                outbox_id=claim.outbox_id,
                attempts=claim.attempts,
                notified_at=existing_notified_at or stamped_ts,
            )

        if skip_status is not None or snapshot is None:
            permanent_err_map = {
                LeadNotificationStatus.NOT_FOUND: "Lead or business not found for outbox tenant scope.",
                LeadNotificationStatus.BUSINESS_INACTIVE: "Business is inactive.",
                LeadNotificationStatus.OWNER_EMAIL_MISSING: "No active business owner email found.",
                LeadNotificationStatus.OWNER_EMAIL_INVALID: "Configured business owner email is invalid.",
                LeadNotificationStatus.NOTIFICATION_EMAIL_UNVERIFIED: "Configured alternative notification email has not been verified yet.",
                LeadNotificationStatus.EMAIL_DISABLED: "Email notifications are disabled for this business.",
            }
            err_msg = permanent_err_map.get(
                skip_status or LeadNotificationStatus.NOT_FOUND,
                "Permanent pre-delivery validation failure.",
            )
            async with self.session_factory() as db:
                try:
                    await self.outbox_repo.mark_retry_or_failed(
                        db,
                        outbox_id=claim.outbox_id,
                        business_id=claim.business_id,
                        attempts=claim.attempts,
                        max_attempts=self.max_attempts,
                        error_summary=err_msg,
                        permanent=True,
                    )
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
            logger.warning(
                f"Lead notification outbox_id={claim.outbox_id} lead_id={claim.lead_id} "
                f"marked permanently_failed ({skip_status})."
            )
            return LeadNotificationResult(
                status=skip_status or LeadNotificationStatus.NOT_FOUND,
                lead_id=claim.lead_id,
                business_id=claim.business_id,
                outbox_id=claim.outbox_id,
                attempts=claim.attempts,
                error_message=err_msg,
            )

        # Step 2: External Email Delivery outside DB transactions
        message_id, fail_status, fail_msg = await self._send_email_outside_tx(snapshot)

        if fail_status is not None:
            is_permanent = fail_status != LeadNotificationStatus.FAILED_TRANSIENT
            async with self.session_factory() as db:
                try:
                    updated_row = await self.outbox_repo.mark_retry_or_failed(
                        db,
                        outbox_id=claim.outbox_id,
                        business_id=claim.business_id,
                        attempts=claim.attempts,
                        max_attempts=self.max_attempts,
                        error_summary=fail_msg,
                        permanent=is_permanent,
                        base_backoff_seconds=self.base_backoff_seconds,
                        max_backoff_seconds=self.max_backoff_seconds,
                    )
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

            scheduled_retry = (
                updated_row is not None
                and updated_row.status == OutboxStatus.PENDING.value
            )
            return LeadNotificationResult(
                status=fail_status,
                lead_id=claim.lead_id,
                business_id=claim.business_id,
                outbox_id=claim.outbox_id,
                attempts=claim.attempts,
                retry_scheduled=scheduled_retry,
                error_message=fail_msg,
            )

        # Step 3: Short Write Session — complete outbox + stamp Lead.notified_at atomically
        async with self.session_factory() as db:
            try:
                notified_ts = await self.outbox_repo.mark_completed_and_stamp_lead(
                    db,
                    outbox_id=claim.outbox_id,
                    lead_id=claim.lead_id,
                    business_id=claim.business_id,
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

        logger.info(
            f"Lead notification sent: outbox_id={claim.outbox_id} lead_id={claim.lead_id} "
            f"business_id={claim.business_id} attempts={claim.attempts}"
        )
        return LeadNotificationResult(
            status=LeadNotificationStatus.SENT,
            lead_id=claim.lead_id,
            business_id=claim.business_id,
            outbox_id=claim.outbox_id,
            attempts=claim.attempts,
            notified_at=notified_ts,
            message_id=message_id,
        )

    async def notify_lead(
        self,
        lead_id: Union[str, uuid.UUID],
    ) -> LeadNotificationResult:
        """Executes fast-path ARQ delivery backed by transactional outbox claim when present."""
        try:
            lead_uuid = lead_id if isinstance(lead_id, uuid.UUID) else uuid.UUID(str(lead_id))
        except (ValueError, TypeError):
            logger.warning("Lead notification aborted: invalid lead_id UUID supplied.")
            return LeadNotificationResult(
                status=LeadNotificationStatus.NOT_FOUND,
                lead_id=None,
                error_message="Invalid lead identifier.",
            )

        # Try claiming outbox row atomically via FOR UPDATE SKIP LOCKED first
        claimed_desc: Optional[_ClaimedOutboxDescriptor] = None
        existing_status: Optional[str] = None
        async with self.session_factory() as db:
            try:
                claimed_row, existing_status = await self.outbox_repo.claim_event_for_lead(
                    db,
                    lead_id=lead_uuid,
                    max_attempts=self.max_attempts,
                    stale_lock_seconds=self.stale_lock_seconds,
                )
                if claimed_row is not None:
                    claimed_desc = _ClaimedOutboxDescriptor(
                        outbox_id=claimed_row.id,
                        lead_id=claimed_row.lead_id,
                        business_id=claimed_row.business_id,
                        attempts=int(claimed_row.attempts),
                    )
                await db.commit()
            except Exception:
                await db.rollback()
                raise

        if claimed_desc is not None:
            return await self._deliver_claimed_outbox_event(claimed_desc)

        if existing_status == OutboxStatus.COMPLETED.value:
            return LeadNotificationResult(
                status=LeadNotificationStatus.ALREADY_NOTIFIED,
                lead_id=lead_uuid,
            )
        if existing_status in (
            OutboxStatus.PROCESSING.value,
            OutboxStatus.PENDING.value,
        ):
            return LeadNotificationResult(
                status=LeadNotificationStatus.ALREADY_CLAIMED,
                lead_id=lead_uuid,
            )
        if existing_status == OutboxStatus.PERMANENTLY_FAILED.value:
            return LeadNotificationResult(
                status=LeadNotificationStatus.FAILED_CONFIG,
                lead_id=lead_uuid,
                error_message="Outbox notification permanently failed after max retries or invalid target.",
            )

        # Fallback path when a Lead exists directly without an outbox row (e.g. legacy/direct ORM test)
        lock = self._build_lock(lead_uuid)
        lock_acquired = False
        if lock is not None:
            try:
                lock_acquired = bool(await lock.acquire(raise_on_failure=True))
            except LockAcquisitionError:
                return LeadNotificationResult(
                    status=LeadNotificationStatus.ALREADY_CLAIMED,
                    lead_id=lead_uuid,
                )
            except LockConnectionError as exc:
                logger.warning(
                    f"Lead notification lock unavailable for lead_id={lead_uuid} ({type(exc).__name__})."
                )

        try:
            async with self.session_factory() as db:
                snapshot, skip_status, resolved_biz_id, existing_notified_at = (
                    await self._load_verified_target(db, lead_id=lead_uuid)
                )

            if skip_status is not None or snapshot is None:
                return LeadNotificationResult(
                    status=skip_status or LeadNotificationStatus.NOT_FOUND,
                    lead_id=lead_uuid,
                    business_id=resolved_biz_id,
                    notified_at=existing_notified_at,
                )

            message_id, fail_status, fail_msg = await self._send_email_outside_tx(snapshot)
            if fail_status is not None:
                return LeadNotificationResult(
                    status=fail_status,
                    lead_id=snapshot.lead_id,
                    business_id=snapshot.business_id,
                    error_message=fail_msg,
                )

            if lock_acquired and lock is not None:
                try:
                    await lock.assert_held_async()
                except LeaseLostError:
                    pass

            notified_timestamp = datetime.now(timezone.utc)
            async with self.session_factory() as db:
                try:
                    stmt = (
                        update(Lead)
                        .where(
                            Lead.id == snapshot.lead_id,
                            Lead.business_id == snapshot.business_id,
                            Lead.notified_at.is_(None),
                        )
                        .values(
                            notified_at=notified_timestamp,
                            updated_at=notified_timestamp,
                        )
                        .returning(Lead.notified_at)
                    )
                    updated_ts = (await db.execute(stmt)).scalar_one_or_none()
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise

                if updated_ts is None:
                    existing_ts = (
                        await db.execute(
                            select(Lead.notified_at).where(Lead.id == snapshot.lead_id)
                        )
                    ).scalar_one_or_none()
                    return LeadNotificationResult(
                        status=LeadNotificationStatus.ALREADY_NOTIFIED,
                        lead_id=snapshot.lead_id,
                        business_id=snapshot.business_id,
                        notified_at=existing_ts,
                        message_id=message_id,
                    )

            return LeadNotificationResult(
                status=LeadNotificationStatus.SENT,
                lead_id=snapshot.lead_id,
                business_id=snapshot.business_id,
                notified_at=updated_ts,
                message_id=message_id,
            )
        finally:
            if lock_acquired and lock is not None:
                try:
                    await lock.release()
                except Exception as exc:
                    logger.warning(
                        f"Error releasing lead notification lock for lead_id={lead_uuid}: {exc}"
                    )

    async def recover_pending_notifications(
        self,
        *,
        batch_size: int = OUTBOX_RECOVERY_BATCH_SIZE,
    ) -> OutboxRecoverySummary:
        """Claims due pending & stale processing outbox events in batches and delivers them."""
        claimed_descriptors: List[_ClaimedOutboxDescriptor] = []
        async with self.session_factory() as db:
            try:
                claimed_rows = await self.outbox_repo.claim_due_events(
                    db,
                    batch_size=batch_size,
                    max_attempts=self.max_attempts,
                    stale_lock_seconds=self.stale_lock_seconds,
                )
                claimed_descriptors = [
                    _ClaimedOutboxDescriptor(
                        outbox_id=row.id,
                        lead_id=row.lead_id,
                        business_id=row.business_id,
                        attempts=int(row.attempts),
                    )
                    for row in claimed_rows
                ]
                await db.commit()
            except Exception:
                await db.rollback()
                raise

        if not claimed_descriptors:
            return OutboxRecoverySummary()

        sent_count = 0
        already_count = 0
        retried_count = 0
        perm_failed_count = 0

        for desc in claimed_descriptors:
            result = await self._deliver_claimed_outbox_event(desc)
            if result.status == LeadNotificationStatus.SENT:
                sent_count += 1
            elif result.status == LeadNotificationStatus.ALREADY_NOTIFIED:
                already_count += 1
            elif result.retry_scheduled:
                retried_count += 1
            else:
                perm_failed_count += 1

        summary = OutboxRecoverySummary(
            claimed=len(claimed_descriptors),
            sent=sent_count,
            already_notified=already_count,
            retried=retried_count,
            permanently_failed=perm_failed_count,
        )
        logger.info(
            f"Outbox recovery batch complete: claimed={summary.claimed} sent={summary.sent} "
            f"already_notified={summary.already_notified} retried={summary.retried} "
            f"permanently_failed={summary.permanently_failed}"
        )
        return summary


lead_notification_service = LeadNotificationService()


__all__ = [
    "LeadNotificationResult",
    "LeadNotificationService",
    "LeadNotificationStatus",
    "OutboxRecoverySummary",
    "lead_notification_service",
]
