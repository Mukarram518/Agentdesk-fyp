"""AgentDesk ARQ Worker Tasks for Document Processing (Phase 5.4E.3).

Defines background tasks executed by the ARQ worker process:
- process_knowledge_file: Coordinates end-to-end background extraction, chunking,
  embedding generation, and storage persistence for uploaded knowledge documents.
- Explicit retry handling using ARQ's Retry mechanism with exponential backoff for transient errors.
- Strict non-retry of permanent document errors (unsupported formats, corruption, etc.).
"""

from datetime import datetime, timezone
from typing import Any, Dict, Union
import uuid

from arq.worker import Retry

from app.core.database import async_session_factory
from app.core.logging import logger
from app.models.notification import NotificationEventType
from app.providers.embeddings import get_embedding_provider
from app.providers.storage import get_storage_provider
from app.repositories.knowledge_file_repository import knowledge_file_repository
from app.repositories.knowledge_repository import knowledge_repository
from app.repositories.lead_outbox_repository import (
    OUTBOX_RECOVERY_BATCH_SIZE,
    compute_outbox_backoff_seconds,
)
from app.services.document_processing_service import (
    DocumentProcessingResult,
    DocumentProcessingService,
    ProcessingResultStatus,
)
from app.services.lead_notification_service import (
    LeadNotificationResult,
    LeadNotificationService,
    LeadNotificationStatus,
    OutboxRecoverySummary,
)
from app.services.whatsapp_inbound_service import (
    WhatsAppInboundProcessResult,
    WhatsAppInboundProcessStatus,
    WhatsAppInboundService,
    WhatsAppRecoverySummary,
)
from app.services.whatsapp_outbound_service import (
    WhatsAppOutboundRecoverySummary,
    WhatsAppOutboundResult,
    WhatsAppOutboundService,
    WhatsAppOutboundStatus,
)
from app.services.analytics_service import (
    AnalyticsSnapshotRunSummary,
    AnalyticsService,
)
from app.services.notification_service import (
    DeliveryAttemptResult,
    DeliveryOutcomeStatus,
    DeliveryRecoverySummary,
    NotificationService,
    notification_service,
)
from app.repositories.message_repository import (
    WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS,
    WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE,
    WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS,
)
from app.repositories.webhook_event_repository import (
    WHATSAPP_RECOVERY_BATCH_SIZE,
    WHATSAPP_RECOVERY_COOLDOWN_SECONDS,
    WHATSAPP_RECOVERY_STALE_SECONDS,
)

MAX_JOB_TRIES: int = 3
BASE_BACKOFF_SECONDS: int = 5


async def process_knowledge_file(
    ctx: Dict[str, Any],
    file_id: Union[str, uuid.UUID],
) -> Dict[str, Any]:
    """ARQ background task executing document extraction, chunking, and vector embedding.

    Guarantees:
    - Accepts file UUID (string or uuid.UUID).
    - Derives business ownership strictly from database records (zero untrusted arguments).
    - Uses shared worker dependencies from `ctx` when available, with safe singleton fallbacks.
    - Finishes cleanly without retry for SUCCESS, ALREADY_READY, NOT_FOUND, or CLAIM_LOST.
    - Distinguishes retryable infrastructure errors (using ARQ Retry) from permanent document failures.
    - Enforces maximum attempt limits based on `ctx['job_try']`.
    - Never leaks internal stack traces, system paths, or secrets to logs or output dicts.

    Args:
        ctx: ARQ worker execution context containing job metadata and shared dependencies.
        file_id: Primary key of the KnowledgeFile to process.

    Returns:
        Structured outcome dictionary describing execution status.

    Raises:
        Retry: When a transient infrastructure error occurs and `job_try < MAX_JOB_TRIES`.
    """
    job_id = ctx.get("job_id", "local")
    job_try = ctx.get("job_try", 1)
    logger.info(f"ARQ task process_knowledge_file started for file {file_id} (job_id={job_id}, try={job_try})")

    # Resolve dependencies from context or fall back to application defaults
    session_factory = ctx.get("session_factory") or async_session_factory
    storage_provider = ctx.get("storage_provider") or get_storage_provider()
    embedding_provider = ctx.get("embedding_provider") or get_embedding_provider()
    file_repo = ctx.get("knowledge_file_repo") or knowledge_file_repository
    knowledge_repo = ctx.get("knowledge_repo") or knowledge_repository
    tokenizer = ctx.get("tokenizer")

    service = DocumentProcessingService(
        session_factory=session_factory,
        storage_provider=storage_provider,
        embedding_provider=embedding_provider,
        knowledge_file_repo=file_repo,
        knowledge_repo=knowledge_repo,
        tokenizer=tokenizer,
    )

    try:
        result: DocumentProcessingResult = await service.process_file(file_id=file_id)

        # 1. Success
        if result.status == ProcessingResultStatus.READY:
            logger.info(
                f"ARQ task successfully processed file {file_id}: "
                f"{result.chunks_created} chunks created for business {result.business_id}."
            )
            return {
                "status": "ready",
                "file_id": str(file_id),
                "business_id": str(result.business_id) if result.business_id else None,
                "chunks_created": result.chunks_created,
            }

        # 2. Already processed (Idempotent no-op)
        if result.status == ProcessingResultStatus.ALREADY_READY:
            logger.info(f"ARQ task: file {file_id} is already in ready status. Skipping without retry.")
            return {
                "status": "already_ready",
                "file_id": str(file_id),
            }

        # 3. File not found / deleted
        if result.status == ProcessingResultStatus.NOT_FOUND:
            logger.warning(f"ARQ task: file {file_id} not found in database. Skipping without retry.")
            return {
                "status": "not_found",
                "file_id": str(file_id),
            }

        # 4. Already claimed by another active worker
        if result.status == ProcessingResultStatus.ALREADY_CLAIMED:
            logger.info(
                f"ARQ task: file {file_id} is actively claimed by another worker process. Skipping duplicate run."
            )
            return {
                "status": "already_claimed",
                "file_id": str(file_id),
            }

        # 5. Claim lost during processing
        if result.status == ProcessingResultStatus.CLAIM_LOST:
            logger.warning(
                f"ARQ task: worker lost lease ownership for file {file_id}. Aborting without retry."
            )
            return {
                "status": "claim_lost",
                "file_id": str(file_id),
                "error": result.error_message,
            }

        # 6. Permanent document failure (unsupported type, corrupt file, blank text) -> Do NOT retry
        if result.status == ProcessingResultStatus.FAILED_PERMANENT:
            logger.warning(
                f"ARQ task: file {file_id} failed permanently: {result.error_message}. Not retrying."
            )
            if result.notification_outbox_ids:
                await notification_service.enqueue_delivery_jobs(
                    result.notification_outbox_ids,
                    arq_pool=ctx.get("redis"),
                )
            return {
                "status": "failed_permanent",
                "file_id": str(file_id),
                "error": result.error_message,
            }

        # 7. Transient infrastructure failure -> Evaluate retry eligibility
        if result.status == ProcessingResultStatus.FAILED_TRANSIENT:
            if job_try < MAX_JOB_TRIES:
                defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
                logger.warning(
                    f"ARQ task: file {file_id} encountered transient error: {result.error_message}. "
                    f"Retrying (attempt {job_try}/{MAX_JOB_TRIES}) in {defer_seconds}s."
                )
                raise Retry(defer=defer_seconds)
            else:
                logger.error(
                    f"ARQ task: file {file_id} exhausted maximum retry attempts ({MAX_JOB_TRIES}). "
                    f"Last error: {result.error_message}."
                )
                if result.business_id is not None:
                    try:
                        async with session_factory() as db:
                            exhausted_outbox_ids = await notification_service.record_event_in_tx(
                                db,
                                business_id=result.business_id,
                                event_type=NotificationEventType.KNOWLEDGE_FILE_FAILED.value,
                                severity="error",
                                title="Knowledge Document Processing Failed",
                                message=(
                                    "Knowledge document processing failed after repeated attempts. "
                                    f"{result.error_message or 'Please re-upload the document.'}"
                                ),
                                idempotency_key=f"kb_file_failed_exhausted:{file_id}",
                                link_url="/knowledge",
                                resource_type="knowledge_file",
                                resource_id=str(file_id),
                            )
                            await db.commit()
                        if exhausted_outbox_ids:
                            await notification_service.enqueue_delivery_jobs(
                                exhausted_outbox_ids,
                                arq_pool=ctx.get("redis"),
                            )
                    except Exception as notify_exc:
                        logger.warning(
                            "Failed recording exhausted KB failure notification file_id=%s (%s)",
                            file_id,
                            type(notify_exc).__name__,
                        )
                return {
                    "status": "failed_transient_max_retries",
                    "file_id": str(file_id),
                    "error": result.error_message,
                }

        # Fallback for unexpected status
        return {
            "status": str(result.status.value),
            "file_id": str(file_id),
            "error": result.error_message,
        }

    except Retry:
        # Re-raise ARQ Retry exceptions directly so the worker runtime handles rescheduling
        raise
    except Exception as exc:
        logger.exception(f"Unexpected unhandled exception in ARQ task process_knowledge_file for file {file_id}: {exc}")
        if job_try < MAX_JOB_TRIES:
            defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
            raise Retry(defer=defer_seconds) from exc
        return {
            "status": "failed_unexpected",
            "file_id": str(file_id),
            "error": "An unexpected error occurred while processing the document.",
        }


async def notify_owner_new_lead(
    ctx: Dict[str, Any],
    lead_id: Union[str, uuid.UUID],
) -> Dict[str, Any]:
    """ARQ background task sending an email alert to the verified business owner for a new lead.

    Guarantees:
    - Re-fetches and verifies Lead, Business, and owner email inside backend DB queries.
    - Keeps email I/O outside DB transactions and updates `Lead.notified_at` only after success.
    - Retries with exponential backoff ONLY on transient email/infrastructure failures.
    - Never exposes personal customer/owner contact info or secrets in logs or job return data.
    """
    job_id = ctx.get("job_id", "local")
    job_try = ctx.get("job_try", 1)
    logger.info(
        f"ARQ task notify_owner_new_lead started for lead {lead_id} (job_id={job_id}, try={job_try})"
    )

    session_factory = ctx.get("session_factory") or async_session_factory
    email_provider = ctx.get("email_provider")
    lock_factory = ctx.get("lock_factory")

    service = LeadNotificationService(
        session_factory=session_factory,
        email_provider=email_provider,
        lock_factory=lock_factory,
    )

    try:
        result: LeadNotificationResult = await service.notify_lead(lead_id=lead_id)

        if result.status in (
            LeadNotificationStatus.SENT,
            LeadNotificationStatus.ALREADY_NOTIFIED,
            LeadNotificationStatus.ALREADY_CLAIMED,
            LeadNotificationStatus.NOT_FOUND,
            LeadNotificationStatus.BUSINESS_INACTIVE,
            LeadNotificationStatus.OWNER_EMAIL_MISSING,
            LeadNotificationStatus.OWNER_EMAIL_INVALID,
            LeadNotificationStatus.FAILED_CONFIG,
        ):
            return {
                "status": result.status.value,
                "lead_id": str(lead_id),
                "business_id": str(result.business_id) if result.business_id else None,
                "notified_at": result.notified_at.isoformat() if result.notified_at else None,
            }

        if result.status == LeadNotificationStatus.FAILED_TRANSIENT:
            if job_try < MAX_JOB_TRIES:
                defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
                logger.warning(
                    f"ARQ task notify_owner_new_lead transient failure for lead {lead_id}; "
                    f"retrying (attempt {job_try}/{MAX_JOB_TRIES}) in {defer_seconds}s."
                )
                raise Retry(defer=defer_seconds)
            logger.error(
                f"ARQ task notify_owner_new_lead exhausted maximum retries ({MAX_JOB_TRIES}) "
                f"for lead {lead_id}."
            )
            return {
                "status": "failed_transient_max_retries",
                "lead_id": str(lead_id),
                "business_id": str(result.business_id) if result.business_id else None,
                "error": result.error_message,
            }

        return {
            "status": str(result.status.value),
            "lead_id": str(lead_id),
        }
    except Retry:
        raise
    except Exception as exc:
        logger.exception(
            f"Unexpected unhandled exception in notify_owner_new_lead for lead {lead_id}: {type(exc).__name__}"
        )
        if job_try < MAX_JOB_TRIES:
            defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
            raise Retry(defer=defer_seconds) from exc
        return {
            "status": "failed_unexpected",
            "lead_id": str(lead_id),
            "error": "An unexpected error occurred while sending lead notification.",
        }


async def recover_pending_lead_notifications(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Scheduled ARQ cron task recovering pending and stale lead notification outbox events.

    Guarantees:
    - Recovers notifications missed during Redis downtime or worker crashes.
    - Claims bounded batches atomically with `FOR UPDATE SKIP LOCKED`.
    - Keeps email I/O outside database transactions and honors bounded exponential backoff.
    - Returns sanitized aggregate counts only (zero customer PII or secrets).
    """
    session_factory = ctx.get("session_factory") or async_session_factory
    email_provider = ctx.get("email_provider")
    outbox_repo = ctx.get("outbox_repo")
    lock_factory = ctx.get("lock_factory")
    batch_size = int(ctx.get("outbox_batch_size") or OUTBOX_RECOVERY_BATCH_SIZE)

    service = LeadNotificationService(
        session_factory=session_factory,
        email_provider=email_provider,
        outbox_repo=outbox_repo,
        lock_factory=lock_factory,
    )

    try:
        summary: OutboxRecoverySummary = await service.recover_pending_notifications(
            batch_size=batch_size,
        )
        return {
            "status": "completed",
            "claimed": summary.claimed,
            "sent": summary.sent,
            "already_notified": summary.already_notified,
            "retried": summary.retried,
            "permanently_failed": summary.permanently_failed,
        }
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task recover_pending_lead_notifications: {type(exc).__name__}"
        )
        return {
            "status": "error",
            "error": "Outbox recovery sweep failed.",
        }


async def process_whatsapp_inbound_event(
    ctx: Dict[str, Any],
    business_id: Union[str, uuid.UUID],
    webhook_event_id: Union[str, uuid.UUID],
) -> Dict[str, Any]:
    """ARQ background task processing an accepted inbound WhatsApp message event.

    Guarantees:
    - Loads WebhookEvent, inbound Message, and Conversation strictly scoped to `business_id`.
    - Prevents duplicate AI turns via per-event distributed lock and reply idempotency.
    - Reuses `AIOrchestrator` with `ChannelType.WHATSAPP` and persists outbound replies
      with `delivery_status="pending"` (no Meta HTTP send in Stage 4).
    - Retries transient failures using ARQ exponential backoff up to `MAX_JOB_TRIES`.
    - Never logs customer message content, phone numbers, or secrets.
    """
    job_id = ctx.get("job_id", "local")
    job_try = ctx.get("job_try", 1)
    logger.info(
        f"ARQ task process_whatsapp_inbound_event started business_id={business_id} "
        f"event_id={webhook_event_id} (job_id={job_id}, try={job_try})"
    )

    session_factory = ctx.get("session_factory") or async_session_factory
    lock_factory = ctx.get("lock_factory")
    orchestrator = ctx.get("orchestrator")
    redis_client = ctx.get("redis")
    arq_pool = ctx.get("arq_pool")
    if arq_pool is None and redis_client is not None and hasattr(redis_client, "enqueue_job"):
        arq_pool = redis_client

    service = WhatsAppInboundService(
        session_factory=session_factory,
        orchestrator=orchestrator,
        lock_factory=lock_factory,
    )

    try:
        result: WhatsAppInboundProcessResult = await service.process_inbound_event(
            business_id=business_id,
            webhook_event_id=webhook_event_id,
            arq_pool=arq_pool,
            redis_client=redis_client,
        )

        if result.status == WhatsAppInboundProcessStatus.FAILED_TRANSIENT:
            if job_try < MAX_JOB_TRIES:
                defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
                logger.warning(
                    f"ARQ task process_whatsapp_inbound_event transient failure for "
                    f"business_id={business_id} event_id={webhook_event_id} "
                    f"code={result.error_code}; retrying (attempt {job_try}/{MAX_JOB_TRIES}) in {defer_seconds}s."
                )
                raise Retry(defer=defer_seconds)
            logger.error(
                f"ARQ task process_whatsapp_inbound_event exhausted retries ({MAX_JOB_TRIES}) "
                f"for business_id={business_id} event_id={webhook_event_id} code={result.error_code}."
            )
            return {
                "status": "failed_transient_max_retries",
                "business_id": str(business_id),
                "webhook_event_id": str(webhook_event_id),
                "error_code": result.error_code,
            }

        return {
            "status": result.status.value,
            "business_id": str(result.business_id or business_id),
            "webhook_event_id": str(result.webhook_event_id or webhook_event_id),
            "conversation_id": str(result.conversation_id) if result.conversation_id else None,
            "inbound_message_id": str(result.inbound_message_id) if result.inbound_message_id else None,
            "outbound_message_id": str(result.outbound_message_id) if result.outbound_message_id else None,
            "error_code": result.error_code,
        }
    except Retry:
        raise
    except Exception as exc:
        logger.exception(
            f"Unexpected unhandled exception in process_whatsapp_inbound_event "
            f"business_id={business_id} event_id={webhook_event_id}: {type(exc).__name__}"
        )
        if job_try < MAX_JOB_TRIES:
            defer_seconds = BASE_BACKOFF_SECONDS * (2 ** (job_try - 1))
            raise Retry(defer=defer_seconds) from exc
        return {
            "status": "failed_unexpected",
            "business_id": str(business_id),
            "webhook_event_id": str(webhook_event_id),
            "error_code": type(exc).__name__,
        }


async def recover_pending_whatsapp_inbound_events(
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """Scheduled ARQ cron task recovering stale or temporarily unqueued WhatsApp inbound events.

    Guarantees:
    - Scans bounded batches of `received` WhatsApp inbound/unsupported events older
      than a short grace window (avoiding races with live webhook requests).
    - Re-enqueues each eligible event deterministically via `process_whatsapp_inbound_event`.
    - Enforces retry cooldowns on transiently failed events so rapid loops cannot occur.
    - Returns aggregate sanitized counts only (zero customer PII or secrets).
    """
    session_factory = ctx.get("session_factory") or async_session_factory
    redis_client = ctx.get("redis")
    arq_pool = ctx.get("arq_pool")
    if arq_pool is None and redis_client is not None and hasattr(redis_client, "enqueue_job"):
        arq_pool = redis_client

    now = ctx.get("now")
    stale_after_seconds = int(
        ctx.get("whatsapp_recovery_stale_seconds", WHATSAPP_RECOVERY_STALE_SECONDS)
    )
    retry_cooldown_seconds = int(
        ctx.get("whatsapp_recovery_cooldown_seconds", WHATSAPP_RECOVERY_COOLDOWN_SECONDS)
    )
    batch_size = int(ctx.get("whatsapp_recovery_batch_size", WHATSAPP_RECOVERY_BATCH_SIZE))

    service = WhatsAppInboundService(session_factory=session_factory)
    try:
        summary: WhatsAppRecoverySummary = await service.recover_pending_events(
            arq_pool=arq_pool,
            now=now,
            stale_after_seconds=stale_after_seconds,
            retry_cooldown_seconds=retry_cooldown_seconds,
            batch_size=batch_size,
        )
        return {
            "status": "completed",
            "scanned": summary.scanned,
            "enqueued": summary.enqueued,
            "deduplicated": summary.deduplicated,
            "errors": summary.errors,
        }
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task recover_pending_whatsapp_inbound_events: {type(exc).__name__}"
        )
        return {
            "status": "error",
            "error": "WhatsApp inbound recovery sweep failed.",
        }


async def send_whatsapp_outbound_message(
    ctx: Dict[str, Any],
    business_id: Union[str, uuid.UUID],
    message_id: Union[str, uuid.UUID],
) -> Dict[str, Any]:
    """ARQ background task delivering a pending WhatsApp assistant message via Meta.

    Guarantees:
    - Claims `pending -> sending` in PostgreSQL before any HTTP call.
    - Retries ONLY confirmed pre-submission failures / explicit 429 rate limits.
    - NEVER retries ambiguous or permanent-rejection outcomes.
    """
    job_id = ctx.get("job_id", "local")
    job_try = ctx.get("job_try", 1)
    logger.info(
        f"ARQ task send_whatsapp_outbound_message started business_id={business_id} "
        f"message_id={message_id} (job_id={job_id}, try={job_try})"
    )

    session_factory = ctx.get("session_factory") or async_session_factory
    messaging_provider = ctx.get("messaging_provider")
    lock_factory = ctx.get("lock_factory")
    redis_client = ctx.get("redis")

    service = WhatsAppOutboundService(
        session_factory=session_factory,
        messaging_provider=messaging_provider,
        lock_factory=lock_factory,
    )

    try:
        result: WhatsAppOutboundResult = await service.send_outbound_message(
            business_id=business_id,
            message_id=message_id,
            redis_client=redis_client,
        )

        if result.status == WhatsAppOutboundStatus.FAILED_RETRYABLE:
            if job_try < MAX_JOB_TRIES:
                exp_backoff = float(BASE_BACKOFF_SECONDS * (2 ** (job_try - 1)))
                retry_after = float(result.retry_after) if result.retry_after is not None else 0.0
                defer_seconds = min(300.0, max(1.0, max(exp_backoff, retry_after)))
                logger.warning(
                    f"ARQ task send_whatsapp_outbound_message retryable pre-submission failure "
                    f"business_id={business_id} message_id={message_id} code={result.error_code}; "
                    f"retrying (attempt {job_try}/{MAX_JOB_TRIES}) in {defer_seconds}s."
                )
                raise Retry(defer=defer_seconds)
            logger.error(
                f"ARQ task send_whatsapp_outbound_message exhausted retries ({MAX_JOB_TRIES}) "
                f"business_id={business_id} message_id={message_id} code={result.error_code}."
            )
            return {
                "status": "failed_retryable_max_retries",
                "business_id": str(business_id),
                "message_id": str(message_id),
                "error_code": result.error_code,
            }

        return {
            "status": result.status.value,
            "business_id": str(result.business_id or business_id),
            "message_id": str(result.message_id or message_id),
            "external_message_id": result.external_message_id,
            "error_code": result.error_code,
        }
    except Retry:
        raise
    except Exception as exc:
        # Never blindly retry uncaught exceptions that may have occurred around HTTP send
        logger.exception(
            f"Unexpected unhandled exception in send_whatsapp_outbound_message "
            f"business_id={business_id} message_id={message_id}: {type(exc).__name__}"
        )
        return {
            "status": "failed_unexpected",
            "business_id": str(business_id),
            "message_id": str(message_id),
            "error_code": type(exc).__name__,
        }


async def recover_pending_whatsapp_outbound_messages(
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """Scheduled ARQ cron task moving crashed `sending` rows to `ambiguous` and re-enqueueing stale `pending` replies."""
    session_factory = ctx.get("session_factory") or async_session_factory
    redis_client = ctx.get("redis")
    arq_pool = ctx.get("arq_pool")
    if arq_pool is None and redis_client is not None and hasattr(redis_client, "enqueue_job"):
        arq_pool = redis_client

    now = ctx.get("now")
    stale_pending_seconds = int(
        ctx.get("whatsapp_outbound_pending_stale_seconds", WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS)
    )
    stale_sending_seconds = int(
        ctx.get("whatsapp_outbound_sending_stale_seconds", WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS)
    )
    batch_size = int(
        ctx.get("whatsapp_outbound_batch_size", WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE)
    )

    service = WhatsAppOutboundService(session_factory=session_factory)
    try:
        summary: WhatsAppOutboundRecoverySummary = await service.recover_pending_outbound_messages(
            arq_pool=arq_pool,
            now=now,
            stale_pending_seconds=stale_pending_seconds,
            stale_sending_seconds=stale_sending_seconds,
            batch_size=batch_size,
        )
        return {
            "status": "completed",
            "stale_sending_marked_ambiguous": summary.stale_sending_marked_ambiguous,
            "pending_scanned": summary.pending_scanned,
            "enqueued": summary.enqueued,
            "deduplicated": summary.deduplicated,
            "errors": summary.errors,
        }
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task recover_pending_whatsapp_outbound_messages: {type(exc).__name__}"
        )
        return {
            "status": "error",
            "error": "WhatsApp outbound recovery sweep failed.",
        }


async def generate_daily_analytics_snapshots(
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """Scheduled ARQ job computing and idempotently upserting daily AnalyticsSnapshot rows."""
    session_factory = ctx.get("session_factory") or async_session_factory
    now_utc = ctx.get("now")
    batch_size = int(ctx.get("analytics_snapshot_batch_size", 100))
    business_ids = ctx.get("business_ids")

    service = AnalyticsService()
    try:
        summary: AnalyticsSnapshotRunSummary = await service.generate_daily_snapshots_batch(
            session_factory=session_factory,
            now_utc=now_utc,
            batch_size=batch_size,
            business_ids=business_ids,
        )
        return {
            "status": "completed",
            "businesses_scanned": summary.businesses_scanned,
            "snapshots_upserted": summary.snapshots_upserted,
            "errors": summary.errors,
        }
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task generate_daily_analytics_snapshots: {type(exc).__name__}"
        )
        return {
            "status": "error",
            "error": "Daily analytics snapshot generation failed.",
        }


async def deliver_notification_outbox_event(
    ctx: Dict[str, Any],
    outbox_id: Union[str, uuid.UUID],
) -> Dict[str, Any]:
    """ARQ task delivering a single generic notification outbox item (Email/SMS)."""
    session_factory = ctx.get("session_factory") or async_session_factory
    email_provider = ctx.get("email_provider")
    sms_provider = ctx.get("sms_provider")

    service = NotificationService(
        session_factory=session_factory,
        email_provider=email_provider,
        sms_provider=sms_provider,
    )
    try:
        result: DeliveryAttemptResult = await service.deliver_outbox_event(outbox_id)
        if (
            result.status == DeliveryOutcomeStatus.FAILED_TRANSIENT
            and result.retry_scheduled
        ):
            defer_seconds = compute_outbox_backoff_seconds(max(1, result.attempts))
            if result.next_retry_at is not None:
                delta = int((result.next_retry_at - datetime.now(timezone.utc)).total_seconds())
                if delta > 0:
                    defer_seconds = delta
            raise Retry(defer=defer_seconds)

        return {
            "status": result.status.value,
            "outbox_id": str(result.outbox_id) if result.outbox_id else str(outbox_id),
            "business_id": str(result.business_id) if result.business_id else None,
            "channel": result.channel,
            "attempts": result.attempts,
            "retry_scheduled": result.retry_scheduled,
            "error": result.error_message,
        }
    except Retry:
        raise
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task deliver_notification_outbox_event for outbox_id={outbox_id}: "
            f"{type(exc).__name__}"
        )
        return {
            "status": "error",
            "outbox_id": str(outbox_id),
            "error": "Unexpected notification delivery failure.",
        }


async def recover_pending_notification_deliveries(
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    """Scheduled ARQ recovery sweep processing due/stale generic notification outbox entries."""
    session_factory = ctx.get("session_factory") or async_session_factory
    email_provider = ctx.get("email_provider")
    sms_provider = ctx.get("sms_provider")
    batch_size = int(ctx.get("notification_batch_size", OUTBOX_RECOVERY_BATCH_SIZE))

    service = NotificationService(
        session_factory=session_factory,
        email_provider=email_provider,
        sms_provider=sms_provider,
    )
    try:
        summary: DeliveryRecoverySummary = await service.recover_pending_deliveries(
            batch_size=batch_size,
        )
        return {
            "status": "completed",
            "claimed": summary.claimed,
            "sent": summary.sent,
            "skipped": summary.skipped,
            "retried": summary.retried,
            "permanently_failed": summary.permanently_failed,
        }
    except Exception as exc:
        logger.exception(
            f"Unexpected error in ARQ task recover_pending_notification_deliveries: {type(exc).__name__}"
        )
        return {
            "status": "error",
            "error": "Notification delivery recovery sweep failed.",
        }

