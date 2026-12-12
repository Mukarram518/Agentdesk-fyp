"""Reliable outbound WhatsApp delivery service (Phase 11 Stage 5)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Optional, Union
import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.distributed_lock import (
    DistributedLock,
    LeaseLostError,
    LockAcquisitionError,
    LockConnectionError,
)
from app.core.logging import logger
from app.models.conversation import ConversationChannel
from app.models.message import MessageDeliveryStatus, MessageRole
from app.providers.messaging import (
    MessagingProvider,
    MessagingProviderError,
    MessagingValidationError,
    WhatsAppSendTextRequest,
    get_messaging_provider,
)
from app.repositories import (
    ConversationRepository,
    MessageRepository,
    WhatsAppIntegrationRepository,
    conversation_repository as default_conversation_repository,
    message_repository as default_message_repository,
    whatsapp_integration_repository as default_whatsapp_integration_repository,
)
from app.repositories.message_repository import (
    WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS,
    WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE,
    WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS,
)

WHATSAPP_OUTBOUND_TASK_NAME = "send_whatsapp_outbound_message"


def build_whatsapp_outbound_job_id(
    message_id: Union[str, uuid.UUID],
    delivery_status_updated_at: Optional[datetime] = None,
) -> str:
    """Build deterministic ARQ job ID scoped to outbound message and retry generation."""
    if delivery_status_updated_at is None:
        return f"wa_outbound:{message_id}"
    return f"wa_outbound:{message_id}:r{int(delivery_status_updated_at.timestamp())}"


class WhatsAppOutboundStatus(str, Enum):
    """Outcome classifications for outbound WhatsApp message delivery."""

    SENT = "sent"
    ALREADY_SENT = "already_sent"
    ALREADY_CLAIMED = "already_claimed"
    NOT_FOUND = "not_found"
    FAILED_RETRYABLE = "failed_retryable"
    FAILED_PERMANENT = "failed_permanent"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class WhatsAppOutboundResult:
    """Sanitized result returned by `WhatsAppOutboundService.send_outbound_message`."""

    status: WhatsAppOutboundStatus
    business_id: Optional[uuid.UUID]
    message_id: Optional[uuid.UUID]
    external_message_id: Optional[str] = None
    retry_after: Optional[float] = None
    error_code: Optional[str] = None


@dataclass(frozen=True)
class WhatsAppOutboundRecoverySummary:
    """Aggregate recovery counts returned by the outbound WhatsApp sweeper."""

    stale_sending_marked_ambiguous: int = 0
    pending_scanned: int = 0
    enqueued: int = 0
    deduplicated: int = 0
    errors: int = 0


def _parse_uuid(value: Union[str, uuid.UUID]) -> Optional[uuid.UUID]:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return uuid.UUID(value.strip())
    except ValueError:
        return None


class WhatsAppOutboundService:
    """Coordinates safe, idempotent outbound Meta WhatsApp message delivery.

    Safety guarantees:
    - Atomically claims `pending -> sending` in PostgreSQL BEFORE calling Meta.
    - Only sends messages claimed by this worker under per-message distributed lock.
    - Distinguishes confirmed pre-submission retryable errors (`sending -> pending`),
      permanent rejections (`sending -> failed`), and ambiguous timeouts/crashes
      (`sending -> ambiguous`), NEVER blindly resending ambiguous submissions.
    - Recovers stale crashed `sending` messages directly to `ambiguous`.
    """

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] = async_session_factory,
        conversation_repo: ConversationRepository = default_conversation_repository,
        message_repo: MessageRepository = default_message_repository,
        integration_repo: WhatsAppIntegrationRepository = default_whatsapp_integration_repository,
        messaging_provider: Optional[MessagingProvider] = None,
        lock_factory: Optional[Callable[[str], Any]] = None,
        lock_ttl_seconds: int = 60,
        lock_heartbeat_interval: float = 10.0,
        lock_acquire_timeout: float = 5.0,
    ) -> None:
        self.session_factory = session_factory
        self.conversation_repo = conversation_repo
        self.message_repo = message_repo
        self.integration_repo = integration_repo
        self.messaging_provider = messaging_provider
        self.lock_factory = lock_factory
        self.lock_ttl_seconds = lock_ttl_seconds
        self.lock_heartbeat_interval = lock_heartbeat_interval
        self.lock_acquire_timeout = lock_acquire_timeout

    def _build_lock(
        self,
        *,
        business_id: uuid.UUID,
        message_id: uuid.UUID,
        redis_client: Optional[Any],
    ) -> Any:
        key = f"lock:wa_outbound:{business_id}:{message_id}"
        if self.lock_factory is not None:
            return self.lock_factory(key)
        return DistributedLock(
            key=key,
            redis_client=redis_client,
            ttl_seconds=self.lock_ttl_seconds,
            heartbeat_interval=self.lock_heartbeat_interval,
            acquire_timeout=self.lock_acquire_timeout,
        )

    async def _transition_claimed_outcome(
        self,
        *,
        business_id: uuid.UUID,
        message_id: uuid.UUID,
        target_status: str,
        external_message_id: Optional[str] = None,
    ) -> bool:
        """Persist `sending -> pending/failed/ambiguous` using a fresh short transaction."""
        async with self.session_factory() as db:
            try:
                if target_status == MessageDeliveryStatus.PENDING.value:
                    updated = await self.message_repo.release_sending_to_pending(
                        db,
                        message_id=message_id,
                        business_id=business_id,
                    )
                else:
                    updated = await self.message_repo.mark_outbound_outcome(
                        db,
                        message_id=message_id,
                        business_id=business_id,
                        delivery_status=target_status,
                        external_message_id=external_message_id,
                    )
                await db.commit()
                return updated is not None
            except Exception as exc:
                logger.warning(
                    "Failed transitioning claimed outbound message_id=%s business_id=%s target=%s error=%s",
                    message_id,
                    business_id,
                    target_status,
                    type(exc).__name__,
                )
                if db.in_transaction():
                    await db.rollback()
                return False

    async def _preserve_ambiguous_after_send_db_error(
        self,
        *,
        business_id: uuid.UUID,
        message_id: uuid.UUID,
        wamid: str,
    ) -> None:
        """Preserve uncertain state (with `wamid` if possible) when saving `sent` fails."""
        saved_with_wamid = await self._transition_claimed_outcome(
            business_id=business_id,
            message_id=message_id,
            target_status=MessageDeliveryStatus.AMBIGUOUS.value,
            external_message_id=wamid,
        )
        if not saved_with_wamid:
            await self._transition_claimed_outcome(
                business_id=business_id,
                message_id=message_id,
                target_status=MessageDeliveryStatus.AMBIGUOUS.value,
                external_message_id=None,
            )

    async def send_outbound_message(
        self,
        *,
        business_id: Union[str, uuid.UUID],
        message_id: Union[str, uuid.UUID],
        redis_client: Optional[Any] = None,
    ) -> WhatsAppOutboundResult:
        """Claim and deliver a single pending WhatsApp assistant message."""
        parsed_business_id = _parse_uuid(business_id)
        parsed_message_id = _parse_uuid(message_id)
        if parsed_business_id is None or parsed_message_id is None:
            return WhatsAppOutboundResult(
                status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                business_id=parsed_business_id,
                message_id=parsed_message_id,
                error_code="invalid_identifier",
            )

        lock = self._build_lock(
            business_id=parsed_business_id,
            message_id=parsed_message_id,
            redis_client=redis_client,
        )

        try:
            await lock.acquire(raise_on_failure=True)
        except LockConnectionError:
            logger.warning(
                "Redis lock unavailable for outbound WhatsApp message_id=%s business_id=%s",
                parsed_message_id,
                parsed_business_id,
            )
            return WhatsAppOutboundResult(
                status=WhatsAppOutboundStatus.FAILED_RETRYABLE,
                business_id=parsed_business_id,
                message_id=parsed_message_id,
                error_code="lock_connection_error",
            )
        except LockAcquisitionError:
            async with self.session_factory() as check_db:
                existing = await self.message_repo.get_by_id(
                    check_db,
                    parsed_message_id,
                    business_id=parsed_business_id,
                )
                if existing is not None:
                    if existing.delivery_status in (
                        MessageDeliveryStatus.SENT.value,
                        MessageDeliveryStatus.DELIVERED.value,
                        MessageDeliveryStatus.READ.value,
                    ):
                        return WhatsAppOutboundResult(
                            status=WhatsAppOutboundStatus.ALREADY_SENT,
                            business_id=parsed_business_id,
                            message_id=parsed_message_id,
                            external_message_id=existing.external_message_id,
                        )
                    if existing.delivery_status in (
                        MessageDeliveryStatus.SENDING.value,
                        MessageDeliveryStatus.AMBIGUOUS.value,
                    ):
                        return WhatsAppOutboundResult(
                            status=WhatsAppOutboundStatus.ALREADY_CLAIMED,
                            business_id=parsed_business_id,
                            message_id=parsed_message_id,
                        )
            return WhatsAppOutboundResult(
                status=WhatsAppOutboundStatus.FAILED_RETRYABLE,
                business_id=parsed_business_id,
                message_id=parsed_message_id,
                error_code="lock_busy",
            )

        try:
            # Phase 1: Inspect message, tenant credentials, validate request, and atomically claim `pending -> sending`
            send_request: Optional[WhatsAppSendTextRequest] = None
            async with self.session_factory() as db:
                msg = await self.message_repo.get_by_id(
                    db,
                    parsed_message_id,
                    business_id=parsed_business_id,
                )
                if msg is None:
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.NOT_FOUND,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code="message_not_found",
                    )

                if msg.role != MessageRole.ASSISTANT.value:
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code="non_assistant_message",
                    )

                if msg.delivery_status in (
                    MessageDeliveryStatus.SENT.value,
                    MessageDeliveryStatus.DELIVERED.value,
                    MessageDeliveryStatus.READ.value,
                ):
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.ALREADY_SENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        external_message_id=msg.external_message_id,
                    )

                if msg.delivery_status == MessageDeliveryStatus.AMBIGUOUS.value:
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.AMBIGUOUS,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        external_message_id=msg.external_message_id,
                        error_code="already_ambiguous",
                    )

                if msg.delivery_status == MessageDeliveryStatus.SENDING.value:
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.ALREADY_CLAIMED,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code="already_sending",
                    )

                if (
                    msg.delivery_status != MessageDeliveryStatus.PENDING.value
                    or msg.external_message_id is not None
                ):
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        external_message_id=msg.external_message_id,
                        error_code="not_pending",
                    )

                conversation = await self.conversation_repo.get_by_id(
                    db,
                    business_id=parsed_business_id,
                    conversation_id=msg.conversation_id,
                )
                if (
                    conversation is None
                    or conversation.channel != ConversationChannel.WHATSAPP.value
                    or not conversation.external_contact_id
                ):
                    await self.message_repo.mark_outbound_outcome(
                        db,
                        message_id=parsed_message_id,
                        business_id=parsed_business_id,
                        delivery_status=MessageDeliveryStatus.FAILED.value,
                    )
                    await db.commit()
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code="invalid_whatsapp_conversation",
                    )

                credentials = await self.integration_repo.get_credentials_by_business_id(
                    db,
                    business_id=parsed_business_id,
                    only_enabled=True,
                    only_active_business=True,
                )
                if credentials is None:
                    await self.message_repo.mark_outbound_outcome(
                        db,
                        message_id=parsed_message_id,
                        business_id=parsed_business_id,
                        delivery_status=MessageDeliveryStatus.FAILED.value,
                    )
                    await db.commit()
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code="whatsapp_integration_unavailable",
                    )

                reply_to_wamid: Optional[str] = None
                if msg.reply_to_id is not None:
                    parent_msg = await self.message_repo.get_by_id(
                        db,
                        msg.reply_to_id,
                        business_id=parsed_business_id,
                    )
                    if parent_msg is not None and parent_msg.external_message_id:
                        reply_to_wamid = parent_msg.external_message_id

                try:
                    send_request = WhatsAppSendTextRequest(
                        credentials=credentials,
                        recipient_phone=conversation.external_contact_id,
                        text_body=msg.content,
                        reply_to_message_id=reply_to_wamid,
                    )
                except MessagingValidationError as exc:
                    await self.message_repo.mark_outbound_outcome(
                        db,
                        message_id=parsed_message_id,
                        business_id=parsed_business_id,
                        delivery_status=MessageDeliveryStatus.FAILED.value,
                    )
                    await db.commit()
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code=exc.error_code or "validation_error",
                    )

                claimed = await self.message_repo.claim_outbound_whatsapp_message(
                    db,
                    message_id=parsed_message_id,
                    business_id=parsed_business_id,
                )
                if claimed is None:
                    await db.rollback()
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.ALREADY_CLAIMED,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                    )
                await db.commit()

            # Verify lock lease before performing external Meta HTTP call
            try:
                await lock.assert_held_async()
            except (LeaseLostError, LockConnectionError) as exc:
                await self._transition_claimed_outcome(
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    target_status=MessageDeliveryStatus.PENDING.value,
                )
                return WhatsAppOutboundResult(
                    status=WhatsAppOutboundStatus.FAILED_RETRYABLE,
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    error_code=f"pre_send_{type(exc).__name__}"[:64],
                )

            # Phase 2: External provider submission (zero open DB transactions)
            assert send_request is not None
            provider = self.messaging_provider or get_messaging_provider()
            try:
                send_result = await provider.send_text(send_request)
            except MessagingProviderError as exc:
                if exc.is_retryable and not exc.is_ambiguous:
                    await self._transition_claimed_outcome(
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        target_status=MessageDeliveryStatus.PENDING.value,
                    )
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.FAILED_RETRYABLE,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        retry_after=getattr(exc, "retry_after", None),
                        error_code=exc.error_code or type(exc).__name__,
                    )
                if exc.is_ambiguous:
                    await self._transition_claimed_outcome(
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        target_status=MessageDeliveryStatus.AMBIGUOUS.value,
                    )
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.AMBIGUOUS,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        error_code=exc.error_code or "ambiguous_provider_error",
                    )
                await self._transition_claimed_outcome(
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    target_status=MessageDeliveryStatus.FAILED.value,
                )
                return WhatsAppOutboundResult(
                    status=WhatsAppOutboundStatus.FAILED_PERMANENT,
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    error_code=exc.error_code or type(exc).__name__,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                safe_code = f"ambiguous_{type(exc).__name__}"[:64]
                logger.warning(
                    "Unexpected outbound transport/provider exception message_id=%s business_id=%s error=%s",
                    parsed_message_id,
                    parsed_business_id,
                    safe_code,
                )
                await self._transition_claimed_outcome(
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    target_status=MessageDeliveryStatus.AMBIGUOUS.value,
                )
                return WhatsAppOutboundResult(
                    status=WhatsAppOutboundStatus.AMBIGUOUS,
                    business_id=parsed_business_id,
                    message_id=parsed_message_id,
                    error_code=safe_code,
                )

            # Phase 3: Persist Meta wamid & `sent` status (never resend if DB write fails!)
            async with self.session_factory() as save_db:
                try:
                    sent_row = await self.message_repo.mark_outbound_sent(
                        save_db,
                        message_id=parsed_message_id,
                        business_id=parsed_business_id,
                        external_message_id=send_result.message_id,
                        sent_at=send_result.sent_at,
                    )
                    await save_db.commit()
                    if sent_row is None:
                        await self._preserve_ambiguous_after_send_db_error(
                            business_id=parsed_business_id,
                            message_id=parsed_message_id,
                            wamid=send_result.message_id,
                        )
                        return WhatsAppOutboundResult(
                            status=WhatsAppOutboundStatus.AMBIGUOUS,
                            business_id=parsed_business_id,
                            message_id=parsed_message_id,
                            external_message_id=send_result.message_id,
                            error_code="post_send_state_mismatch",
                        )
                except (SQLAlchemyError, Exception) as exc:
                    safe_code = f"post_send_{type(exc).__name__}"[:64]
                    logger.error(
                        "Failed persisting Meta wamid after send acceptance message_id=%s business_id=%s error=%s",
                        parsed_message_id,
                        parsed_business_id,
                        safe_code,
                    )
                    if save_db.in_transaction():
                        await save_db.rollback()
                    await self._preserve_ambiguous_after_send_db_error(
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        wamid=send_result.message_id,
                    )
                    return WhatsAppOutboundResult(
                        status=WhatsAppOutboundStatus.AMBIGUOUS,
                        business_id=parsed_business_id,
                        message_id=parsed_message_id,
                        external_message_id=send_result.message_id,
                        error_code=safe_code,
                    )

            return WhatsAppOutboundResult(
                status=WhatsAppOutboundStatus.SENT,
                business_id=parsed_business_id,
                message_id=parsed_message_id,
                external_message_id=send_result.message_id,
            )
        finally:
            try:
                await asyncio.shield(lock.release())
            except Exception as exc:
                logger.warning(
                    "Failed releasing outbound WhatsApp lock message_id=%s business_id=%s error=%s",
                    parsed_message_id,
                    parsed_business_id,
                    type(exc).__name__,
                )

    async def recover_pending_outbound_messages(
        self,
        *,
        arq_pool: Any,
        now: Optional[datetime] = None,
        stale_pending_seconds: int = WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS,
        stale_sending_seconds: int = WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS,
        batch_size: int = WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE,
    ) -> WhatsAppOutboundRecoverySummary:
        """Recover stale crashed `sending` messages to `ambiguous` and re-enqueue stale `pending` replies."""
        async with self.session_factory() as db:
            moved_ambiguous = await self.message_repo.recover_stale_sending_messages_to_ambiguous(
                db,
                now=now,
                stale_sending_seconds=stale_sending_seconds,
                batch_size=batch_size,
            )
            pending_messages = await self.message_repo.list_pending_outbound_whatsapp_messages(
                db,
                now=now,
                stale_after_seconds=stale_pending_seconds,
                batch_size=batch_size,
            )
            if db.in_transaction():
                await db.commit()

        scanned = len(pending_messages)
        if not scanned:
            return WhatsAppOutboundRecoverySummary(
                stale_sending_marked_ambiguous=moved_ambiguous,
            )

        if arq_pool is None:
            return WhatsAppOutboundRecoverySummary(
                stale_sending_marked_ambiguous=moved_ambiguous,
                pending_scanned=scanned,
                enqueued=0,
                deduplicated=0,
                errors=scanned,
            )

        enqueued = 0
        deduplicated = 0
        errors = 0

        for msg in pending_messages:
            job_id = build_whatsapp_outbound_job_id(
                msg.id,
                delivery_status_updated_at=msg.delivery_status_updated_at,
            )
            try:
                job = await arq_pool.enqueue_job(
                    WHATSAPP_OUTBOUND_TASK_NAME,
                    str(msg.business_id),
                    str(msg.id),
                    _job_id=job_id,
                )
                if job is None:
                    deduplicated += 1
                else:
                    enqueued += 1
            except Exception as exc:
                errors += 1
                logger.warning(
                    "Failed re-enqueueing pending outbound WhatsApp message_id=%s business_id=%s error=%s",
                    msg.id,
                    msg.business_id,
                    type(exc).__name__,
                )

        return WhatsAppOutboundRecoverySummary(
            stale_sending_marked_ambiguous=moved_ambiguous,
            pending_scanned=scanned,
            enqueued=enqueued,
            deduplicated=deduplicated,
            errors=errors,
        )


whatsapp_outbound_service = WhatsAppOutboundService()
