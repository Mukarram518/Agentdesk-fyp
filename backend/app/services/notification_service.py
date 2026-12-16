"""Notification service managing in-app alerts, channel preferences, and async Email/SMS delivery (Phase 17 Stage 2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import enum
from typing import Any, Dict, List, Optional, Sequence, Union
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.distributed_lock import (
    DistributedLock,
    LockAcquisitionError,
    LockConnectionError,
)
from app.core.logging import logger
from app.core.validators import normalize_pakistani_phone, validate_and_normalize_email
from app.models.business import Business
from app.models.business_member import BusinessMember, MemberRole
from app.models.notification import (
    NotificationChannel,
    NotificationDeliveryOutbox,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationSeverity,
    VALID_NOTIFICATION_EVENT_TYPES,
    default_notification_event_preferences,
)
from app.models.user import User
from app.providers.email import (
    EmailConfigurationError,
    EmailDeliveryError,
    EmailMessage,
    EmailProvider,
    get_email_provider,
    render_event_notification_email,
)
from app.providers.sms import (
    SMSConfigurationError,
    SMSDeliveryError,
    SMSMessage,
    SMSProvider,
    SMSValidationError,
    get_sms_provider,
)
from app.repositories.lead_outbox_repository import (
    MAX_OUTBOX_ATTEMPTS,
    OUTBOX_BASE_BACKOFF_SECONDS,
    OUTBOX_MAX_BACKOFF_SECONDS,
    OUTBOX_RECOVERY_BATCH_SIZE,
    OUTBOX_STALE_LOCK_SECONDS,
)
from app.repositories.notification_repository import (
    NotificationDeliveryOutboxRepository,
    NotificationRepository,
    notification_delivery_outbox_repository as default_delivery_repo,
    notification_repository as default_notification_repo,
)
from app.schemas.notification import (
    NotificationListResponse,
    NotificationPreferencesResponse,
    NotificationPreferencesUpdate,
    NotificationResponse,
)

DELIVER_NOTIFICATION_TASK_NAME = "deliver_notification_outbox_event"


class DeliveryOutcomeStatus(str, enum.Enum):
    """Deterministic statuses returned by Email/SMS outbox delivery attempts."""

    SENT = "sent"
    SKIPPED_DISABLED = "skipped_disabled"
    ALREADY_COMPLETED = "already_completed"
    ALREADY_CLAIMED = "already_claimed"
    NOT_FOUND = "not_found"
    BUSINESS_INACTIVE = "business_inactive"
    RECIPIENT_MISSING = "recipient_missing"
    RECIPIENT_UNVERIFIED = "recipient_unverified"
    FAILED_CONFIG = "failed_config"
    FAILED_TRANSIENT = "failed_transient"
    FAILED_PERMANENT = "failed_permanent"


@dataclass(frozen=True)
class DeliveryAttemptResult:
    status: DeliveryOutcomeStatus
    outbox_id: Optional[uuid.UUID] = None
    business_id: Optional[uuid.UUID] = None
    channel: Optional[str] = None
    attempts: int = 0
    retry_scheduled: bool = False
    next_retry_at: Optional[datetime] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class DeliveryRecoverySummary:
    claimed: int = 0
    sent: int = 0
    skipped: int = 0
    retried: int = 0
    permanently_failed: int = 0


def _sanitize_plain_text(value: str, *, max_length: int, fallback: str = "") -> str:
    if not isinstance(value, str):
        return fallback
    cleaned = "".join(
        ch if (ord(ch) >= 32 and ord(ch) != 127) or ch == "\n" else " "
        for ch in value
    ).strip()
    if not cleaned:
        return fallback
    return cleaned[:max_length]


def _sanitize_internal_link(link_url: Optional[str]) -> Optional[str]:
    """Allows only safe relative dashboard paths starting with '/'."""
    if not isinstance(link_url, str):
        return None
    cleaned = link_url.strip()
    if not cleaned or not cleaned.startswith("/") or cleaned.startswith("//"):
        return None
    return cleaned[:255]


def _merge_event_preferences(raw: Any) -> Dict[str, bool]:
    merged = default_notification_event_preferences()
    if isinstance(raw, dict):
        for key, val in raw.items():
            if key in VALID_NOTIFICATION_EVENT_TYPES and isinstance(val, bool):
                merged[key] = val
    return merged


def _build_sms_body(title: str, message: str) -> str:
    clean_title = _sanitize_plain_text(title, max_length=80, fallback="AgentDesk Alert")
    clean_msg = _sanitize_plain_text(message, max_length=220, fallback="")
    combined = f"AgentDesk: {clean_title}. {clean_msg}".strip() if clean_msg else f"AgentDesk: {clean_title}"
    return combined[:320]


class NotificationService:
    """Coordinates tenant-scoped in-app notifications, preferences, and Email/SMS outbox delivery."""

    def __init__(
        self,
        *,
        session_factory: Optional[async_sessionmaker] = None,
        notif_repo: Optional[NotificationRepository] = None,
        delivery_repo: Optional[NotificationDeliveryOutboxRepository] = None,
        email_provider: Optional[EmailProvider] = None,
        sms_provider: Optional[SMSProvider] = None,
        lock_ttl_seconds: int = 60,
        max_attempts: int = MAX_OUTBOX_ATTEMPTS,
        base_backoff_seconds: int = OUTBOX_BASE_BACKOFF_SECONDS,
        max_backoff_seconds: int = OUTBOX_MAX_BACKOFF_SECONDS,
        stale_lock_seconds: int = OUTBOX_STALE_LOCK_SECONDS,
    ) -> None:
        self.session_factory = session_factory or async_session_factory
        self.notif_repo = notif_repo or default_notification_repo
        self.delivery_repo = delivery_repo or default_delivery_repo
        self.email_provider = email_provider
        self.sms_provider = sms_provider
        self.lock_ttl_seconds = lock_ttl_seconds
        self.max_attempts = max_attempts
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.stale_lock_seconds = stale_lock_seconds

    async def _load_active_business(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Business:
        stmt = select(Business).where(
            Business.id == business_id,
            Business.is_active == True,  # noqa: E712
        )
        business = (await db.execute(stmt)).scalar_one_or_none()
        if business is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Active business not found.",
            )
        return business

    async def _resolve_owner_login_email(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Optional[str]:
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

    def build_preferences_response(
        self,
        business: Business,
        *,
        owner_login_email: Optional[str],
    ) -> NotificationPreferencesResponse:
        settings = get_settings()
        suggested_login = (
            owner_login_email.strip().lower()
            if isinstance(owner_login_email, str) and owner_login_email.strip()
            else None
        )
        configured_email = getattr(business, "notification_email", None)
        email_verified = bool(getattr(business, "notification_email_verified", False))
        if configured_email:
            effective_email = configured_email if email_verified else None
        else:
            effective_email = suggested_login

        email_enabled = bool(getattr(business, "notification_email_enabled", True))
        sms_enabled = bool(getattr(business, "notification_sms_enabled", False))
        sms_phone = getattr(business, "notification_sms_phone", None)
        sms_provider_name = str(getattr(settings, "SMS_PROVIDER", "console") or "console").strip().lower()

        return NotificationPreferencesResponse(
            business_id=business.id,
            in_app_enabled=bool(getattr(business, "notification_in_app_enabled", True)),
            email_enabled=email_enabled,
            sms_enabled=sms_enabled,
            sms_phone_number=sms_phone,
            events=_merge_event_preferences(getattr(business, "notification_event_preferences", None)),
            notification_email=configured_email,
            notification_email_verified=email_verified,
            suggested_login_email=suggested_login,
            effective_email_recipient=effective_email,
            email_delivery_ready=bool(email_enabled and effective_email),
            google_calendar_account_email=getattr(business, "google_calendar_account_email", None),
            sms_provider=sms_provider_name,
            sms_delivery_ready=bool(sms_enabled and sms_phone),
            updated_at=business.updated_at,
        )

    async def get_preferences(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        owner_login_email: Optional[str],
    ) -> NotificationPreferencesResponse:
        business = await self._load_active_business(db, business_id=business_id)
        return self.build_preferences_response(business, owner_login_email=owner_login_email)

    async def update_preferences(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        owner_login_email: Optional[str],
        payload: NotificationPreferencesUpdate,
    ) -> NotificationPreferencesResponse:
        business = await self._load_active_business(db, business_id=business_id)
        fields_set = set(payload.model_fields_set)

        next_in_app = (
            bool(payload.in_app_enabled)
            if "in_app_enabled" in fields_set and payload.in_app_enabled is not None
            else bool(business.notification_in_app_enabled)
        )
        next_email_enabled = (
            bool(payload.email_enabled)
            if "email_enabled" in fields_set and payload.email_enabled is not None
            else bool(business.notification_email_enabled)
        )
        next_sms_enabled = (
            bool(payload.sms_enabled)
            if "sms_enabled" in fields_set and payload.sms_enabled is not None
            else bool(business.notification_sms_enabled)
        )
        next_sms_phone = (
            payload.sms_phone_number
            if "sms_phone_number" in fields_set
            else business.notification_sms_phone
        )

        if next_sms_enabled and not next_sms_phone:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Enter a valid Pakistani mobile number (+923XXXXXXXXX) before enabling SMS alerts.",
            )

        current_events = _merge_event_preferences(business.notification_event_preferences)
        if "events" in fields_set and payload.events is not None:
            for key, val in payload.events.items():
                if key in VALID_NOTIFICATION_EVENT_TYPES:
                    current_events[key] = bool(val)

        business.notification_in_app_enabled = next_in_app
        business.notification_email_enabled = next_email_enabled
        business.notification_sms_enabled = next_sms_enabled
        business.notification_sms_phone = next_sms_phone
        business.notification_event_preferences = current_events

        await db.commit()
        await db.refresh(business)
        return self.build_preferences_response(business, owner_login_email=owner_login_email)

    async def list_notifications(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        unread_only: bool = False,
        event_type: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> NotificationListResponse:
        if event_type is not None and event_type not in VALID_NOTIFICATION_EVENT_TYPES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid notification event_type filter.",
            )
        items, total, unread_count = await self.notif_repo.list_by_business(
            db,
            business_id=business_id,
            unread_only=unread_only,
            event_type=event_type,
            limit=limit,
            offset=offset,
        )
        return NotificationListResponse(
            items=[NotificationResponse.model_validate(item) for item in items],
            total=total,
            unread_count=unread_count,
            limit=limit,
            offset=offset,
        )

    async def get_unread_count(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> int:
        return await self.notif_repo.count_unread(db, business_id=business_id)

    async def mark_notification_read(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        notification_id: uuid.UUID,
    ) -> NotificationResponse:
        updated = await self.notif_repo.mark_read(
            db,
            business_id=business_id,
            notification_id=notification_id,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Notification not found.",
            )
        await db.commit()
        await db.refresh(updated)
        return NotificationResponse.model_validate(updated)

    async def mark_all_read(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> int:
        updated_count = await self.notif_repo.mark_all_read(db, business_id=business_id)
        await db.commit()
        return updated_count

    async def record_event_in_tx(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        event_type: str,
        title: str,
        message: str,
        idempotency_key: str,
        severity: str = NotificationSeverity.INFO.value,
        link_url: Optional[str] = None,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        include_email: bool = True,
        include_sms: bool = True,
    ) -> List[uuid.UUID]:
        """Persists in-app notification + Email/SMS outbox entries inside the caller's DB transaction."""
        if event_type not in VALID_NOTIFICATION_EVENT_TYPES:
            raise ValueError(f"Unsupported notification event_type '{event_type}'.")

        business = (
            await db.execute(
                select(Business).where(
                    Business.id == business_id,
                    Business.is_active == True,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if business is None:
            return []

        events_prefs = _merge_event_preferences(business.notification_event_preferences)
        if not events_prefs.get(event_type, True):
            return []

        safe_title = _sanitize_plain_text(title, max_length=160, fallback="Business Notification")
        safe_message = _sanitize_plain_text(message, max_length=600, fallback=safe_title)
        safe_link = _sanitize_internal_link(link_url)

        notification_id: Optional[uuid.UUID] = None
        if bool(getattr(business, "notification_in_app_enabled", True)):
            notif, _ = await self.notif_repo.create_idempotent(
                db,
                business_id=business.id,
                event_type=event_type,
                severity=severity,
                title=safe_title,
                message=safe_message,
                idempotency_key=idempotency_key,
                link_url=safe_link,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            notification_id = notif.id

        queued_outbox_ids: List[uuid.UUID] = []

        # Avoid duplicating lead capture emails when `hot_lead` fires (`LeadNotificationOutbox` handles those)
        effective_email = (
            include_email
            and event_type != NotificationEventType.HOT_LEAD.value
            and bool(getattr(business, "notification_email_enabled", True))
        )
        if effective_email:
            email_outbox, created_email = await self.delivery_repo.create_idempotent(
                db,
                business_id=business.id,
                notification_id=notification_id,
                event_type=event_type,
                channel=NotificationChannel.EMAIL.value,
                title=safe_title,
                message=safe_message,
                idempotency_key=idempotency_key,
                link_url=safe_link,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            if created_email:
                queued_outbox_ids.append(email_outbox.id)

        effective_sms = (
            include_sms
            and bool(getattr(business, "notification_sms_enabled", False))
            and bool(getattr(business, "notification_sms_phone", None))
        )
        if effective_sms:
            sms_outbox, created_sms = await self.delivery_repo.create_idempotent(
                db,
                business_id=business.id,
                notification_id=notification_id,
                event_type=event_type,
                channel=NotificationChannel.SMS.value,
                title=safe_title,
                message=safe_message,
                idempotency_key=idempotency_key,
                link_url=safe_link,
                resource_type=resource_type,
                resource_id=resource_id,
            )
            if created_sms:
                queued_outbox_ids.append(sms_outbox.id)

        return queued_outbox_ids

    async def enqueue_delivery_jobs(
        self,
        outbox_ids: Sequence[uuid.UUID],
        *,
        arq_pool: Optional[Any] = None,
    ) -> int:
        """Enqueues ARQ notification delivery jobs post-commit without ever failing callers."""
        if not outbox_ids or arq_pool is None:
            return 0
        enqueued = 0
        for oid in outbox_ids:
            try:
                await arq_pool.enqueue_job(
                    DELIVER_NOTIFICATION_TASK_NAME,
                    str(oid),
                    _job_id=f"notif_delivery:{oid}",
                )
                enqueued += 1
            except Exception as exc:
                logger.warning(
                    "Failed to enqueue notification delivery outbox_id=%s (%s); recovery cron will pick up.",
                    oid,
                    type(exc).__name__,
                )
        return enqueued

    def _build_lock(self, outbox_id: uuid.UUID) -> DistributedLock:
        return DistributedLock(
            key=f"lock:notif_delivery:{outbox_id}",
            ttl_seconds=self.lock_ttl_seconds,
            heartbeat_interval=max(5.0, float(self.lock_ttl_seconds) / 3.0),
            acquire_timeout=0.0,
        )

    async def _deliver_claimed_row(
        self,
        *,
        outbox_id: uuid.UUID,
        business_id: uuid.UUID,
        channel: str,
        event_type: str,
        title: str,
        message: str,
        link_url: Optional[str],
        attempts: int,
        created_at: Optional[datetime],
    ) -> DeliveryAttemptResult:
        # 1. Read business + recipient target in short transaction
        async with self.session_factory() as db:
            business = (
                await db.execute(select(Business).where(Business.id == business_id))
            ).scalar_one_or_none()
            if business is None:
                await self.delivery_repo.mark_retry_or_failed(
                    db,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    attempts=attempts,
                    max_attempts=self.max_attempts,
                    error_summary="Business record not found.",
                    permanent=True,
                )
                await db.commit()
                return DeliveryAttemptResult(
                    status=DeliveryOutcomeStatus.NOT_FOUND,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    channel=channel,
                )

            if not bool(business.is_active):
                await self.delivery_repo.mark_retry_or_failed(
                    db,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    attempts=attempts,
                    max_attempts=self.max_attempts,
                    error_summary="Business is inactive.",
                    permanent=True,
                )
                await db.commit()
                return DeliveryAttemptResult(
                    status=DeliveryOutcomeStatus.BUSINESS_INACTIVE,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    channel=channel,
                )

            target_email: Optional[str] = None
            target_phone: Optional[str] = None
            skip_status: Optional[DeliveryOutcomeStatus] = None
            perm_reason: Optional[str] = None

            if channel == NotificationChannel.EMAIL.value:
                if not bool(getattr(business, "notification_email_enabled", True)):
                    skip_status = DeliveryOutcomeStatus.SKIPPED_DISABLED
                else:
                    configured = getattr(business, "notification_email", None)
                    if configured is not None and str(configured).strip():
                        if not bool(getattr(business, "notification_email_verified", False)):
                            skip_status = DeliveryOutcomeStatus.RECIPIENT_UNVERIFIED
                            perm_reason = "Alternative notification email has not been verified."
                        else:
                            email_res = validate_and_normalize_email(
                                configured, field_name="Notification email"
                            )
                            if email_res.is_valid and email_res.normalized_email:
                                target_email = email_res.normalized_email
                            else:
                                skip_status = DeliveryOutcomeStatus.RECIPIENT_MISSING
                                perm_reason = "Configured notification email is invalid."
                    else:
                        owner_email = await self._resolve_owner_login_email(
                            db, business_id=business.id
                        )
                        if not owner_email:
                            skip_status = DeliveryOutcomeStatus.RECIPIENT_MISSING
                            perm_reason = "No active business owner login email available."
                        else:
                            email_res = validate_and_normalize_email(
                                owner_email, field_name="Owner login email"
                            )
                            if email_res.is_valid and email_res.normalized_email:
                                target_email = email_res.normalized_email
                            else:
                                skip_status = DeliveryOutcomeStatus.RECIPIENT_MISSING
                                perm_reason = "Business owner email is invalid."
            elif channel == NotificationChannel.SMS.value:
                if not bool(getattr(business, "notification_sms_enabled", False)):
                    skip_status = DeliveryOutcomeStatus.SKIPPED_DISABLED
                else:
                    raw_phone = getattr(business, "notification_sms_phone", None)
                    phone_res = normalize_pakistani_phone(raw_phone, field_name="SMS recipient")
                    if phone_res.is_valid and phone_res.normalized_phone:
                        target_phone = phone_res.normalized_phone
                    else:
                        skip_status = DeliveryOutcomeStatus.RECIPIENT_MISSING
                        perm_reason = "SMS phone number is missing or invalid."
            else:
                skip_status = DeliveryOutcomeStatus.FAILED_PERMANENT
                perm_reason = "Unsupported notification delivery channel."

            business_name = business.name

        if skip_status == DeliveryOutcomeStatus.SKIPPED_DISABLED:
            async with self.session_factory() as db:
                await self.delivery_repo.mark_completed(
                    db,
                    outbox_id=outbox_id,
                    business_id=business_id,
                )
                await db.commit()
            return DeliveryAttemptResult(
                status=DeliveryOutcomeStatus.SKIPPED_DISABLED,
                outbox_id=outbox_id,
                business_id=business_id,
                channel=channel,
            )

        if skip_status is not None:
            async with self.session_factory() as db:
                await self.delivery_repo.mark_retry_or_failed(
                    db,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    attempts=attempts,
                    max_attempts=self.max_attempts,
                    error_summary=perm_reason or "Invalid notification target.",
                    permanent=True,
                )
                await db.commit()
            return DeliveryAttemptResult(
                status=skip_status,
                outbox_id=outbox_id,
                business_id=business_id,
                channel=channel,
                error_message=perm_reason,
            )

        # 2. Deliver outside DB transaction
        settings = get_settings()
        err_status: Optional[DeliveryOutcomeStatus] = None
        err_msg: Optional[str] = None

        if channel == NotificationChannel.EMAIL.value and target_email:
            try:
                provider = self.email_provider or get_email_provider()
                base_frontend = (settings.FRONTEND_URL or "http://localhost:3000").rstrip("/")
                action_url = f"{base_frontend}{link_url}" if link_url else base_frontend
                subject, html_body, text_body = render_event_notification_email(
                    business_name=business_name,
                    event_type=event_type,
                    severity="info",
                    title=title,
                    message=message,
                    action_url=action_url,
                    created_at=created_at,
                )
                send_res = await provider.send(
                    EmailMessage(
                        recipient=target_email,
                        subject=subject,
                        html_body=html_body,
                        text_body=text_body,
                        from_email=getattr(settings, "EMAIL_FROM", None),
                        metadata={
                            "business_id": str(business_id),
                            "event_type": event_type,
                            "outbox_id": str(outbox_id),
                        },
                    )
                )
                if not send_res.success:
                    raise EmailDeliveryError(
                        send_res.error or "Email provider returned unsuccessful result.",
                        provider_name=provider.provider_name,
                    )
            except EmailConfigurationError as exc:
                err_status = DeliveryOutcomeStatus.FAILED_CONFIG
                err_msg = exc.message
            except Exception as exc:
                err_status = DeliveryOutcomeStatus.FAILED_TRANSIENT
                err_msg = f"Email delivery failed ({type(exc).__name__})."

        elif channel == NotificationChannel.SMS.value and target_phone:
            try:
                sms_prov = self.sms_provider or get_sms_provider()
                sms_res = await sms_prov.send(
                    SMSMessage(
                        recipient=target_phone,
                        body=_build_sms_body(title, message),
                        from_number=getattr(settings, "TWILIO_FROM_NUMBER", None),
                        metadata={
                            "business_id": str(business_id),
                            "event_type": event_type,
                            "outbox_id": str(outbox_id),
                        },
                    )
                )
                if not sms_res.success:
                    raise SMSDeliveryError(
                        sms_res.error or "SMS provider returned unsuccessful result.",
                        provider_name=sms_prov.provider_name,
                        is_retryable=True,
                    )
            except (SMSConfigurationError, SMSValidationError) as exc:
                err_status = DeliveryOutcomeStatus.FAILED_CONFIG
                err_msg = exc.message
            except SMSDeliveryError as exc:
                err_status = (
                    DeliveryOutcomeStatus.FAILED_TRANSIENT
                    if exc.is_retryable
                    else DeliveryOutcomeStatus.FAILED_PERMANENT
                )
                err_msg = exc.message
            except Exception as exc:
                err_status = DeliveryOutcomeStatus.FAILED_TRANSIENT
                err_msg = f"SMS delivery failed ({type(exc).__name__})."

        if err_status is not None:
            is_perm = err_status != DeliveryOutcomeStatus.FAILED_TRANSIENT
            retry_scheduled = False
            next_retry_at: Optional[datetime] = None
            async with self.session_factory() as db:
                updated = await self.delivery_repo.mark_retry_or_failed(
                    db,
                    outbox_id=outbox_id,
                    business_id=business_id,
                    attempts=attempts,
                    max_attempts=self.max_attempts,
                    error_summary=err_msg,
                    permanent=is_perm,
                    base_backoff_seconds=self.base_backoff_seconds,
                    max_backoff_seconds=self.max_backoff_seconds,
                )
                await db.commit()
                if updated and updated.status == NotificationDeliveryStatus.PERMANENTLY_FAILED.value:
                    err_status = DeliveryOutcomeStatus.FAILED_PERMANENT
                elif (
                    err_status == DeliveryOutcomeStatus.FAILED_TRANSIENT
                    and updated is not None
                    and updated.status == NotificationDeliveryStatus.PENDING.value
                ):
                    retry_scheduled = True
                    next_retry_at = updated.next_attempt_at
            return DeliveryAttemptResult(
                status=err_status,
                outbox_id=outbox_id,
                business_id=business_id,
                channel=channel,
                attempts=attempts,
                retry_scheduled=retry_scheduled,
                next_retry_at=next_retry_at,
                error_message=err_msg,
            )

        async with self.session_factory() as db:
            await self.delivery_repo.mark_completed(
                db,
                outbox_id=outbox_id,
                business_id=business_id,
            )
            await db.commit()
        return DeliveryAttemptResult(
            status=DeliveryOutcomeStatus.SENT,
            outbox_id=outbox_id,
            business_id=business_id,
            channel=channel,
            attempts=attempts,
        )

    async def deliver_outbox_event(
        self,
        outbox_id: Union[str, uuid.UUID],
    ) -> DeliveryAttemptResult:
        """Delivers a single notification outbox entry cleanly under distributed lock + SKIP LOCKED."""
        try:
            parsed_id = outbox_id if isinstance(outbox_id, uuid.UUID) else uuid.UUID(str(outbox_id))
        except (ValueError, TypeError):
            return DeliveryAttemptResult(status=DeliveryOutcomeStatus.NOT_FOUND)

        claimed_row: Optional[NotificationDeliveryOutbox] = None
        existing_status: Optional[str] = None
        async with self.session_factory() as db:
            claimed_row, existing_status = await self.delivery_repo.claim_by_id(
                db,
                outbox_id=parsed_id,
                max_attempts=self.max_attempts,
                stale_lock_seconds=self.stale_lock_seconds,
            )
            await db.commit()

        if claimed_row is None:
            if existing_status == NotificationDeliveryStatus.COMPLETED.value:
                return DeliveryAttemptResult(
                    status=DeliveryOutcomeStatus.ALREADY_COMPLETED,
                    outbox_id=parsed_id,
                )
            if existing_status in (
                NotificationDeliveryStatus.PROCESSING.value,
                NotificationDeliveryStatus.PENDING.value,
            ):
                return DeliveryAttemptResult(
                    status=DeliveryOutcomeStatus.ALREADY_CLAIMED,
                    outbox_id=parsed_id,
                )
            return DeliveryAttemptResult(
                status=DeliveryOutcomeStatus.NOT_FOUND,
                outbox_id=parsed_id,
            )

        try:
            async with self._build_lock(claimed_row.id):
                return await self._deliver_claimed_row(
                    outbox_id=claimed_row.id,
                    business_id=claimed_row.business_id,
                    channel=claimed_row.channel,
                    event_type=claimed_row.event_type,
                    title=claimed_row.title,
                    message=claimed_row.message,
                    link_url=claimed_row.link_url,
                    attempts=int(claimed_row.attempts),
                    created_at=claimed_row.created_at,
                )
        except (LockAcquisitionError, LockConnectionError):
            # Fallback delivery when lock Redis is temporarily unavailable or held elsewhere
            return DeliveryAttemptResult(
                status=DeliveryOutcomeStatus.ALREADY_CLAIMED,
                outbox_id=claimed_row.id,
                business_id=claimed_row.business_id,
                channel=claimed_row.channel,
            )

    async def recover_pending_deliveries(
        self,
        *,
        batch_size: int = OUTBOX_RECOVERY_BATCH_SIZE,
    ) -> DeliveryRecoverySummary:
        """Claims due pending & stale notification delivery rows and executes them."""
        async with self.session_factory() as db:
            claimed = await self.delivery_repo.claim_pending_batch(
                db,
                batch_size=batch_size,
                max_attempts=self.max_attempts,
                stale_lock_seconds=self.stale_lock_seconds,
            )
            await db.commit()

        if not claimed:
            return DeliveryRecoverySummary()

        sent = 0
        skipped = 0
        retried = 0
        permanently_failed = 0

        for row in claimed:
            res = await self._deliver_claimed_row(
                outbox_id=row.id,
                business_id=row.business_id,
                channel=row.channel,
                event_type=row.event_type,
                title=row.title,
                message=row.message,
                link_url=row.link_url,
                attempts=int(row.attempts),
                created_at=row.created_at,
            )
            if res.status == DeliveryOutcomeStatus.SENT:
                sent += 1
            elif res.status == DeliveryOutcomeStatus.SKIPPED_DISABLED:
                skipped += 1
            elif res.status == DeliveryOutcomeStatus.FAILED_TRANSIENT:
                retried += 1
            else:
                permanently_failed += 1

        return DeliveryRecoverySummary(
            claimed=len(claimed),
            sent=sent,
            skipped=skipped,
            retried=retried,
            permanently_failed=permanently_failed,
        )


notification_service = NotificationService()
