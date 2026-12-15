"""Asynchronous processing service for accepted inbound WhatsApp messages (Phase 11 Stage 4)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Callable, List, Optional, Union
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
from app.models.business import Business
from app.models.message import MessageDeliveryStatus, MessageRole
from app.models.webhook_event import WebhookEventStatus
from app.orchestrator.language import LanguageCode, detect_language
from app.orchestrator.schemas import AgentConfig, AgentTurnInput, AgentTurnOutput, ChannelType
from app.orchestrator.service import AIOrchestrator, FALLBACK_RESPONSES
from app.providers.llm.schemas import ChatMessage, MessageRole as LLMMessageRole
from app.repositories import (
    BusinessRepository,
    ConversationRepository,
    MessageRepository,
    WebhookEventRepository,
    WhatsAppIntegrationRepository,
    business_repository as default_business_repository,
    conversation_repository as default_conversation_repository,
    message_repository as default_message_repository,
    webhook_event_repository as default_webhook_event_repository,
    whatsapp_integration_repository as default_whatsapp_integration_repository,
)
from app.repositories.webhook_event_repository import (
    WHATSAPP_RECOVERY_BATCH_SIZE,
    WHATSAPP_RECOVERY_COOLDOWN_SECONDS,
    WHATSAPP_RECOVERY_STALE_SECONDS,
)
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)
from app.services.whatsapp_webhook_service import (
    WHATSAPP_INBOUND_TASK_NAME,
    build_whatsapp_inbound_job_id,
)
from app.services.whatsapp_outbound_service import (
    WHATSAPP_OUTBOUND_TASK_NAME,
    build_whatsapp_outbound_job_id,
)


UNSUPPORTED_WHATSAPP_MEDIA_RESPONSES = {
    LanguageCode.EN: (
        "I can currently only process text messages on WhatsApp. "
        "Please send your message as text so I can help you."
    ),
    LanguageCode.UR: (
        "میں فی الحال واٹس ایپ پر صرف تحریری پیغامات پڑھ سکتا ہوں۔ "
        "براہ کرم اپنا پیغام ٹیکسٹ میں بھیجیں تاکہ میں آپ کی مدد کر سکوں۔"
    ),
    LanguageCode.MIXED: (
        "Main abhi WhatsApp par sirf text messages parh sakta hoon. "
        "Barah-e-karam apna message text mein bhejein taake main aap ki madad kar sakoon."
    ),
}

_UNSUPPORTED_PREFIX = "[Unsupported WhatsApp message type:"


class WhatsAppInboundProcessStatus(str, Enum):
    """Terminal or retryable outcome states for queued inbound WhatsApp processing."""

    PROCESSED = "processed"
    ALREADY_PROCESSED = "already_processed"
    IGNORED = "ignored"
    NOT_FOUND = "not_found"
    FAILED_TRANSIENT = "failed_transient"
    FAILED_TERMINAL = "failed_terminal"


@dataclass(frozen=True)
class WhatsAppInboundProcessResult:
    """Sanitized outcome record returned by `WhatsAppInboundService`."""

    status: WhatsAppInboundProcessStatus
    business_id: Optional[uuid.UUID]
    webhook_event_id: Optional[uuid.UUID]
    conversation_id: Optional[uuid.UUID] = None
    inbound_message_id: Optional[uuid.UUID] = None
    outbound_message_id: Optional[uuid.UUID] = None
    error_code: Optional[str] = None


@dataclass(frozen=True)
class WhatsAppRecoverySummary:
    """Aggregate recovery counts returned by the WhatsApp inbound sweeper."""

    scanned: int = 0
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


def _extract_unsupported_caption(content: str) -> Optional[str]:
    if not content.startswith(_UNSUPPORTED_PREFIX):
        return None
    idx = content.find("]")
    if idx == -1:
        return None
    caption = content[idx + 1 :].strip()
    return caption or None


def _resolve_preferred_language_code(
    *,
    text_sample: Optional[str],
    conversation_language: Optional[str],
    has_prior_history: bool,
    language_priority: Optional[List[str]],
) -> LanguageCode:
    if text_sample and text_sample.strip():
        return detect_language(text_sample, language_priority=language_priority)
    if has_prior_history and conversation_language in {
        LanguageCode.EN.value,
        LanguageCode.UR.value,
        LanguageCode.MIXED.value,
    }:
        return LanguageCode(conversation_language)
    for pref in language_priority or []:
        if pref in {
            LanguageCode.EN.value,
            LanguageCode.UR.value,
            LanguageCode.MIXED.value,
        }:
            return LanguageCode(pref)
    if conversation_language in {
        LanguageCode.EN.value,
        LanguageCode.UR.value,
        LanguageCode.MIXED.value,
    }:
        return LanguageCode(conversation_language)
    return LanguageCode.EN


class WhatsAppInboundService:
    """Processes persisted inbound WhatsApp webhook events asynchronously via `AIOrchestrator`.

    Guarantees:
    - Strictly enforces `business_id` tenant scoping across WebhookEvent, Business,
      WhatsAppIntegration, Conversation, and Message queries.
    - Prevents duplicate AI turns across concurrent workers or ARQ retries using
      a per-event Redis distributed lock plus DB reply idempotency checks.
    - Keeps external LLM inference outside open PostgreSQL write transactions.
    - Prepares outbound assistant replies with `delivery_status="pending"` only
      (never performs Meta outbound HTTP delivery in Stage 4).
    """

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] = async_session_factory,
        business_repo: BusinessRepository = default_business_repository,
        integration_repo: WhatsAppIntegrationRepository = default_whatsapp_integration_repository,
        webhook_event_repo: WebhookEventRepository = default_webhook_event_repository,
        conversation_repo: ConversationRepository = default_conversation_repository,
        message_repo: MessageRepository = default_message_repository,
        agent_config_service: AgentConfigService = default_agent_config_service,
        orchestrator: Optional[AIOrchestrator] = None,
        lock_factory: Optional[Callable[[str], Any]] = None,
        lock_ttl_seconds: int = 60,
        lock_heartbeat_interval: float = 10.0,
        lock_acquire_timeout: float = 5.0,
    ) -> None:
        self.session_factory = session_factory
        self.business_repo = business_repo
        self.integration_repo = integration_repo
        self.webhook_event_repo = webhook_event_repo
        self.conversation_repo = conversation_repo
        self.message_repo = message_repo
        self.agent_config_service = agent_config_service
        self.orchestrator = orchestrator or AIOrchestrator()
        self.lock_factory = lock_factory
        self.lock_ttl_seconds = lock_ttl_seconds
        self.lock_heartbeat_interval = lock_heartbeat_interval
        self.lock_acquire_timeout = lock_acquire_timeout

    def _build_lock(
        self,
        *,
        business_id: uuid.UUID,
        webhook_event_id: uuid.UUID,
        redis_client: Optional[Any],
    ) -> Any:
        key = f"lock:wa_inbound:{business_id}:{webhook_event_id}"
        if self.lock_factory is not None:
            return self.lock_factory(key)
        return DistributedLock(
            key=key,
            redis_client=redis_client,
            ttl_seconds=self.lock_ttl_seconds,
            heartbeat_interval=self.lock_heartbeat_interval,
            acquire_timeout=self.lock_acquire_timeout,
        )

    async def _record_transient_retry_safe(
        self,
        db: AsyncSession,
        *,
        event_id: uuid.UUID,
        business_id: uuid.UUID,
        error_code: Optional[str] = None,
    ) -> None:
        """Keep `status='received'` recoverable and record cooldown timestamp."""
        try:
            if db.in_transaction():
                await db.rollback()
            await self.webhook_event_repo.record_transient_retry(
                db,
                event_id=event_id,
                business_id=business_id,
                error_code=error_code,
            )
            await db.commit()
        except Exception as exc:
            logger.warning(
                "Failed to record transient retry state event_id=%s business_id=%s error=%s",
                event_id,
                business_id,
                type(exc).__name__,
            )
            if db.in_transaction():
                await db.rollback()

    async def process_inbound_event(
        self,
        *,
        business_id: Union[str, uuid.UUID],
        webhook_event_id: Union[str, uuid.UUID],
        arq_pool: Optional[Any] = None,
        redis_client: Optional[Any] = None,
    ) -> WhatsAppInboundProcessResult:
        """Load a persisted inbound WhatsApp event, run orchestrator or localized fallback, and stage pending reply."""
        parsed_business_id = _parse_uuid(business_id)
        parsed_event_id = _parse_uuid(webhook_event_id)
        if parsed_business_id is None or parsed_event_id is None:
            return WhatsAppInboundProcessResult(
                status=WhatsAppInboundProcessStatus.FAILED_TERMINAL,
                business_id=parsed_business_id,
                webhook_event_id=parsed_event_id,
                error_code="invalid_identifier",
            )

        lock = self._build_lock(
            business_id=parsed_business_id,
            webhook_event_id=parsed_event_id,
            redis_client=redis_client,
        )

        try:
            await lock.acquire(raise_on_failure=True)
        except LockConnectionError:
            logger.warning(
                "Redis lock connection unavailable for WhatsApp event_id=%s business_id=%s",
                parsed_event_id,
                parsed_business_id,
            )
            async with self.session_factory() as retry_db:
                await self._record_transient_retry_safe(
                    retry_db,
                    event_id=parsed_event_id,
                    business_id=parsed_business_id,
                    error_code="lock_connection_error",
                )
            return WhatsAppInboundProcessResult(
                status=WhatsAppInboundProcessStatus.FAILED_TRANSIENT,
                business_id=parsed_business_id,
                webhook_event_id=parsed_event_id,
                error_code="lock_connection_error",
            )
        except LockAcquisitionError:
            async with self.session_factory() as check_db:
                existing_event = await self.webhook_event_repo.get_by_id(
                    check_db,
                    event_id=parsed_event_id,
                    business_id=parsed_business_id,
                )
                if existing_event is not None and existing_event.status in (
                    WebhookEventStatus.PROCESSED.value,
                    WebhookEventStatus.IGNORED.value,
                ):
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.ALREADY_PROCESSED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                    )
            return WhatsAppInboundProcessResult(
                status=WhatsAppInboundProcessStatus.FAILED_TRANSIENT,
                business_id=parsed_business_id,
                webhook_event_id=parsed_event_id,
                error_code="lock_busy",
            )

        try:
            async with self.session_factory() as db:
                event = await self.webhook_event_repo.get_by_id(
                    db,
                    event_id=parsed_event_id,
                    business_id=parsed_business_id,
                )
                if event is None:
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.NOT_FOUND,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        error_code="webhook_event_not_found",
                    )

                if event.status in (
                    WebhookEventStatus.PROCESSED.value,
                    WebhookEventStatus.IGNORED.value,
                ):
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.ALREADY_PROCESSED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                    )

                if event.event_type not in ("inbound_message", "unsupported_message"):
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.IGNORED.value,
                        error_code="non_inbound_event_type",
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.IGNORED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        error_code="non_inbound_event_type",
                    )

                business: Optional[Business] = await self.business_repo.get_by_id(
                    db,
                    parsed_business_id,
                )
                if business is None or not business.is_active:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.IGNORED.value,
                        error_code="business_inactive_or_missing",
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.IGNORED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        error_code="business_inactive_or_missing",
                    )

                integration = await self.integration_repo.get_by_business_id(
                    db,
                    business_id=parsed_business_id,
                    only_active_business=True,
                    include_access_token=False,
                )
                if integration is None or not integration.is_enabled:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.IGNORED.value,
                        error_code="whatsapp_integration_disabled",
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.IGNORED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        error_code="whatsapp_integration_disabled",
                    )

                inbound_msg = await self.message_repo.get_by_business_external_message_id(
                    db,
                    business_id=parsed_business_id,
                    external_message_id=event.external_event_id,
                )
                if inbound_msg is None or inbound_msg.role != MessageRole.USER.value:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.FAILED.value,
                        error_code="inbound_message_not_found",
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.FAILED_TERMINAL,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        error_code="inbound_message_not_found",
                    )

                existing_reply = await self.message_repo.get_reply_by_user_message_id(
                    db,
                    user_message_id=inbound_msg.id,
                    business_id=parsed_business_id,
                )
                if existing_reply is not None and existing_reply.business_id == parsed_business_id:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.PROCESSED.value,
                        error_code=None,
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.ALREADY_PROCESSED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        conversation_id=inbound_msg.conversation_id,
                        inbound_message_id=inbound_msg.id,
                        outbound_message_id=existing_reply.id,
                    )

                conversation = await self.conversation_repo.get_by_id(
                    db,
                    business_id=parsed_business_id,
                    conversation_id=inbound_msg.conversation_id,
                )
                if conversation is None:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.FAILED.value,
                        error_code="conversation_not_found",
                    )
                    await db.commit()
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.FAILED_TERMINAL,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        inbound_message_id=inbound_msg.id,
                        error_code="conversation_not_found",
                    )

                db_config = await self.agent_config_service.get_config(
                    db,
                    business_id=parsed_business_id,
                )
                agent_config = (
                    AgentConfig.from_orm_model(db_config)
                    if db_config is not None
                    else AgentConfig(business_id=parsed_business_id)
                )

                if not agent_config.chat_enabled:
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.IGNORED.value,
                        error_code="chat_disabled",
                    )
                    await db.commit()
                    logger.info(
                        "Ignored inbound WhatsApp message because chat is disabled business_id=%s event_id=%s",
                        parsed_business_id,
                        parsed_event_id,
                    )
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.IGNORED,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        conversation_id=conversation.id,
                        inbound_message_id=inbound_msg.id,
                        error_code="chat_disabled",
                    )

                recent_db_messages = await self.conversation_repo.get_recent_messages(
                    db,
                    business_id=parsed_business_id,
                    conversation_id=conversation.id,
                    limit=20,
                )
                prior_messages = [m for m in recent_db_messages if m.id != inbound_msg.id]
                history = [
                    ChatMessage(
                        role=(
                            LLMMessageRole.USER
                            if m.role == MessageRole.USER.value
                            else LLMMessageRole.ASSISTANT
                        ),
                        content=m.content,
                    )
                    for m in prior_messages
                ]

                # Ensure zero open write transactions before calling external AI inference
                if db.in_transaction():
                    await db.commit()

                detected_language: LanguageCode
                reply_content: str

                if event.event_type == "unsupported_message":
                    caption = _extract_unsupported_caption(inbound_msg.content)
                    detected_language = _resolve_preferred_language_code(
                        text_sample=caption,
                        conversation_language=conversation.language,
                        has_prior_history=bool(prior_messages),
                        language_priority=agent_config.language_priority,
                    )
                    reply_content = UNSUPPORTED_WHATSAPP_MEDIA_RESPONSES.get(
                        detected_language,
                        UNSUPPORTED_WHATSAPP_MEDIA_RESPONSES[LanguageCode.EN],
                    )
                else:
                    detected_language = detect_language(
                        inbound_msg.content,
                        language_priority=agent_config.language_priority,
                    )
                    turn_input = AgentTurnInput(
                        business_id=parsed_business_id,
                        channel=ChannelType.WHATSAPP,
                        message=inbound_msg.content,
                        conversation_id=conversation.id,
                        customer_id=conversation.external_contact_id,
                        history=history,
                    )
                    try:
                        turn_output: AgentTurnOutput = await self.orchestrator.handle_turn(
                            db=db,
                            turn_input=turn_input,
                            agent_config=agent_config,
                            business=business,
                            arq_pool=arq_pool,
                        )
                    except (asyncio.CancelledError,):
                        raise
                    except Exception as exc:
                        safe_code = f"orchestrator_{type(exc).__name__}"[:64]
                        logger.warning(
                            "WhatsApp AI orchestration failed event_id=%s business_id=%s error=%s",
                            parsed_event_id,
                            parsed_business_id,
                            safe_code,
                        )
                        await self._record_transient_retry_safe(
                            db,
                            event_id=parsed_event_id,
                            business_id=parsed_business_id,
                            error_code=safe_code,
                        )
                        return WhatsAppInboundProcessResult(
                            status=WhatsAppInboundProcessStatus.FAILED_TRANSIENT,
                            business_id=parsed_business_id,
                            webhook_event_id=parsed_event_id,
                            conversation_id=conversation.id,
                            inbound_message_id=inbound_msg.id,
                            error_code=safe_code,
                        )

                    if turn_output is not None and turn_output.language is not None:
                        detected_language = turn_output.language

                    raw_reply = (
                        turn_output.response.strip()
                        if turn_output is not None and isinstance(turn_output.response, str)
                        else ""
                    )
                    if not raw_reply:
                        reply_content = FALLBACK_RESPONSES.get(
                            detected_language,
                            FALLBACK_RESPONSES[LanguageCode.EN],
                        )
                    else:
                        reply_content = raw_reply

                try:
                    await lock.assert_held_async()
                except (LeaseLostError, LockConnectionError) as exc:
                    safe_code = f"lock_{type(exc).__name__}"[:64]
                    logger.warning(
                        "Lost distributed lock lease before persisting WhatsApp reply event_id=%s business_id=%s",
                        parsed_event_id,
                        parsed_business_id,
                    )
                    await self._record_transient_retry_safe(
                        db,
                        event_id=parsed_event_id,
                        business_id=parsed_business_id,
                        error_code=safe_code,
                    )
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.FAILED_TRANSIENT,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        conversation_id=conversation.id,
                        inbound_message_id=inbound_msg.id,
                        error_code=safe_code,
                    )

                try:
                    outbound_msg, _ = await self.message_repo.create_assistant_reply_idempotent(
                        db=db,
                        conversation_id=conversation.id,
                        business_id=parsed_business_id,
                        content=reply_content,
                        reply_to_id=inbound_msg.id,
                        delivery_status=MessageDeliveryStatus.PENDING.value,
                    )
                    if conversation.language != detected_language.value:
                        await self.conversation_repo.update_language(
                            db=db,
                            business_id=parsed_business_id,
                            conversation_id=conversation.id,
                            language=detected_language.value,
                        )
                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=parsed_event_id,
                        business_id=parsed_business_id,
                        status=WebhookEventStatus.PROCESSED.value,
                        error_code=None,
                    )
                    await db.commit()
                except SQLAlchemyError as exc:
                    safe_code = f"persistence_{type(exc).__name__}"[:64]
                    logger.warning(
                        "Database persistence error for WhatsApp reply event_id=%s business_id=%s error=%s",
                        parsed_event_id,
                        parsed_business_id,
                        safe_code,
                    )
                    await self._record_transient_retry_safe(
                        db,
                        event_id=parsed_event_id,
                        business_id=parsed_business_id,
                        error_code=safe_code,
                    )
                    return WhatsAppInboundProcessResult(
                        status=WhatsAppInboundProcessStatus.FAILED_TRANSIENT,
                        business_id=parsed_business_id,
                        webhook_event_id=parsed_event_id,
                        conversation_id=conversation.id,
                        inbound_message_id=inbound_msg.id,
                        error_code=safe_code,
                    )

                if (
                    arq_pool is not None
                    and outbound_msg.delivery_status == MessageDeliveryStatus.PENDING.value
                ):
                    outbound_job_id = build_whatsapp_outbound_job_id(
                        outbound_msg.id,
                        delivery_status_updated_at=outbound_msg.delivery_status_updated_at,
                    )
                    try:
                        await arq_pool.enqueue_job(
                            WHATSAPP_OUTBOUND_TASK_NAME,
                            str(parsed_business_id),
                            str(outbound_msg.id),
                            _job_id=outbound_job_id,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Failed to enqueue outbound WhatsApp reply message_id=%s business_id=%s error=%s",
                            outbound_msg.id,
                            parsed_business_id,
                            type(exc).__name__,
                        )

                return WhatsAppInboundProcessResult(
                    status=WhatsAppInboundProcessStatus.PROCESSED,
                    business_id=parsed_business_id,
                    webhook_event_id=parsed_event_id,
                    conversation_id=conversation.id,
                    inbound_message_id=inbound_msg.id,
                    outbound_message_id=outbound_msg.id,
                )
        finally:
            try:
                await asyncio.shield(lock.release())
            except Exception as exc:
                logger.warning(
                    "Failed releasing distributed lock for WhatsApp event_id=%s business_id=%s error=%s",
                    parsed_event_id,
                    parsed_business_id,
                    type(exc).__name__,
                )

    async def recover_pending_events(
        self,
        *,
        arq_pool: Any,
        now: Optional[datetime] = None,
        stale_after_seconds: int = WHATSAPP_RECOVERY_STALE_SECONDS,
        retry_cooldown_seconds: int = WHATSAPP_RECOVERY_COOLDOWN_SECONDS,
        batch_size: int = WHATSAPP_RECOVERY_BATCH_SIZE,
    ) -> WhatsAppRecoverySummary:
        """Scan bounded stale `received` WhatsApp events and re-enqueue deterministically."""
        async with self.session_factory() as db:
            stale_events = await self.webhook_event_repo.list_stale_pending_whatsapp_events(
                db,
                now=now,
                stale_after_seconds=stale_after_seconds,
                retry_cooldown_seconds=retry_cooldown_seconds,
                batch_size=batch_size,
            )
            if db.in_transaction():
                await db.commit()

        scanned = len(stale_events)
        if not scanned:
            return WhatsAppRecoverySummary()

        if arq_pool is None:
            return WhatsAppRecoverySummary(
                scanned=scanned,
                enqueued=0,
                deduplicated=0,
                errors=scanned,
            )

        enqueued = 0
        deduplicated = 0
        errors = 0

        for ev in stale_events:
            if ev.business_id is None:
                continue
            job_id = build_whatsapp_inbound_job_id(ev.id, processed_at=ev.processed_at)
            try:
                job = await arq_pool.enqueue_job(
                    WHATSAPP_INBOUND_TASK_NAME,
                    str(ev.business_id),
                    str(ev.id),
                    _job_id=job_id,
                )
                if job is None:
                    deduplicated += 1
                else:
                    enqueued += 1
            except Exception as exc:
                errors += 1
                logger.warning(
                    "WhatsApp recovery enqueue failed event_id=%s business_id=%s error=%s",
                    ev.id,
                    ev.business_id,
                    type(exc).__name__,
                )

        return WhatsAppRecoverySummary(
            scanned=scanned,
            enqueued=enqueued,
            deduplicated=deduplicated,
            errors=errors,
        )


whatsapp_inbound_service = WhatsAppInboundService()
