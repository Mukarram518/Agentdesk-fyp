"""Service for verified WhatsApp webhook tenant resolution, inbound persistence, and queueing (Phase 11 Stages 3-4)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional, Tuple, Union
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.models.message import MessageRole, VALID_MESSAGE_DELIVERY_STATUSES
from app.models.webhook_event import WebhookEventStatus
from app.orchestrator.language import detect_language
from app.providers.messaging.base import normalize_whatsapp_recipient
from app.repositories import (
    ConversationRepository,
    MessageRepository,
    WebhookEventRepository,
    WhatsAppIntegrationRepository,
    conversation_repository as default_conversation_repository,
    message_repository as default_message_repository,
    webhook_event_repository as default_webhook_event_repository,
    whatsapp_integration_repository as default_whatsapp_integration_repository,
)
from app.schemas.whatsapp_webhook import (
    WhatsAppWebhookAckResponse,
    WhatsAppWebhookPayload,
    WhatsAppWebhookStatus,
)

WHATSAPP_WEBHOOK_PROVIDER = "whatsapp"
WHATSAPP_INBOUND_TASK_NAME = "process_whatsapp_inbound_event"


def build_whatsapp_inbound_job_id(
    event_id: Union[str, uuid.UUID],
    processed_at: Optional[datetime] = None,
) -> str:
    """Build deterministic ARQ job ID scoped to webhook event and retry generation."""
    if processed_at is None:
        return f"wa_inbound:{event_id}"
    return f"wa_inbound:{event_id}:r{int(processed_at.timestamp())}"


def _format_unsupported_inbound_content(msg_type: str, caption: Optional[str]) -> str:
    prefix = f"[Unsupported WhatsApp message type: {msg_type}]"
    if caption:
        return f"{prefix} {caption[:1000]}"
    return prefix


def _parse_unix_timestamp(raw_ts: Optional[str]) -> Optional[datetime]:
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    try:
        epoch_seconds = int(raw_ts.strip())
    except ValueError:
        return None
    if epoch_seconds <= 0:
        return None
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)


def _build_status_event_id(status_item: WhatsAppWebhookStatus) -> str:
    return f"status:{status_item.id}:{status_item.status.strip().lower()}"


class WhatsAppWebhookService:
    """Coordinates verified Meta webhook tenant resolution, deduplication, and inbound queueing.

    Responsibilities:
    - Resolve tenant business strictly from verified `metadata.phone_number_id` in DB.
    - Record unique webhook events atomically via `WebhookEventRepository`.
    - Persist inbound customer WhatsApp messages and active conversations idempotently
      before returning 200 ACK.
    - Process delivery-status updates separately without triggering AI turns.
    - Enqueue accepted inbound events to ARQ only after DB commit.
    """

    def __init__(
        self,
        integration_repo: WhatsAppIntegrationRepository = default_whatsapp_integration_repository,
        webhook_event_repo: WebhookEventRepository = default_webhook_event_repository,
        conversation_repo: ConversationRepository = default_conversation_repository,
        message_repo: MessageRepository = default_message_repository,
    ) -> None:
        self.integration_repo = integration_repo
        self.webhook_event_repo = webhook_event_repo
        self.conversation_repo = conversation_repo
        self.message_repo = message_repo

    async def process_verified_webhook(
        self,
        db: AsyncSession,
        *,
        payload: WhatsAppWebhookPayload,
        arq_pool: Optional[Any] = None,
    ) -> WhatsAppWebhookAckResponse:
        """Process a signature-verified Meta WhatsApp webhook payload."""
        processed_events = 0
        duplicate_events = 0
        inbound_message_events = 0
        status_events = 0
        ignored_events = 0
        queued_inbound_events: List[Tuple[uuid.UUID, uuid.UUID, Optional[datetime]]] = []

        for entry in payload.entry:
            for change in entry.changes:
                if change.field != "messages" or change.value is None:
                    ignored_events += 1
                    continue

                value = change.value
                phone_number_id = value.metadata.phone_number_id
                integration = await self.integration_repo.get_by_phone_number_id(
                    db,
                    phone_number_id=phone_number_id,
                    only_enabled=True,
                    only_active_business=True,
                    include_access_token=False,
                )
                resolved_business_id = (
                    integration.business_id if integration is not None else None
                )

                # 1. Persist and enqueue inbound customer messages (text & unsupported media)
                for msg in value.messages:
                    msg_type = msg.type.strip().lower()
                    is_supported_text = (
                        msg_type == "text"
                        and msg.text is not None
                        and bool(msg.text.body.strip())
                    )
                    is_blank_text = msg_type == "text" and not is_supported_text
                    event_type = (
                        "inbound_message"
                        if is_supported_text
                        else "unsupported_message"
                    )

                    event, created = await self.webhook_event_repo.record_if_new(
                        db,
                        provider=WHATSAPP_WEBHOOK_PROVIDER,
                        external_event_id=msg.id,
                        event_type=event_type,
                        business_id=resolved_business_id,
                        status=WebhookEventStatus.RECEIVED.value,
                    )
                    if not created:
                        duplicate_events += 1
                        if (
                            resolved_business_id is not None
                            and event.business_id == resolved_business_id
                            and event.event_type in ("inbound_message", "unsupported_message")
                            and event.status == WebhookEventStatus.RECEIVED.value
                        ):
                            queued_inbound_events.append(
                                (event.business_id, event.id, event.processed_at)
                            )
                        continue

                    if resolved_business_id is None:
                        await self.webhook_event_repo.mark_status(
                            db,
                            event_id=event.id,
                            status=WebhookEventStatus.IGNORED.value,
                            error_code="unknown_phone_number_id",
                        )
                        ignored_events += 1
                        logger.info(
                            "Ignored inbound WhatsApp message for unknown phone_number_id=%s",
                            phone_number_id,
                        )
                        continue

                    if is_blank_text:
                        await self.webhook_event_repo.mark_status(
                            db,
                            event_id=event.id,
                            business_id=resolved_business_id,
                            status=WebhookEventStatus.IGNORED.value,
                            error_code="empty_text_message",
                        )
                        ignored_events += 1
                        continue

                    try:
                        normalized_digits = normalize_whatsapp_recipient(msg.from_number)
                    except ValueError:
                        await self.webhook_event_repo.mark_status(
                            db,
                            event_id=event.id,
                            business_id=resolved_business_id,
                            status=WebhookEventStatus.IGNORED.value,
                            error_code="invalid_sender_phone",
                        )
                        ignored_events += 1
                        logger.info(
                            "Ignored inbound WhatsApp message with invalid sender phone business_id=%s",
                            resolved_business_id,
                        )
                        continue

                    external_contact_id = f"+{normalized_digits}"
                    caption = None if is_supported_text else msg.extract_media_caption()
                    inbound_content = (
                        msg.text.body.strip()
                        if is_supported_text and msg.text is not None
                        else _format_unsupported_inbound_content(msg_type, caption)
                    )
                    initial_lang_text = (
                        inbound_content if is_supported_text else (caption or "")
                    )
                    initial_language = (
                        detect_language(initial_lang_text)
                        if initial_lang_text
                        else "en"
                    )

                    conversation, _ = (
                        await self.conversation_repo.get_or_create_active_whatsapp_conversation(
                            db,
                            business_id=resolved_business_id,
                            external_contact_id=external_contact_id,
                            language=initial_language,
                        )
                    )
                    await self.message_repo.create_whatsapp_message_idempotent(
                        db,
                        conversation_id=conversation.id,
                        business_id=resolved_business_id,
                        role=MessageRole.USER.value,
                        content=inbound_content,
                        external_message_id=msg.id,
                    )

                    queued_inbound_events.append((resolved_business_id, event.id, None))
                    if is_supported_text:
                        inbound_message_events += 1
                    processed_events += 1

                # 2. Process delivery status updates separately from inbound AI events
                for status_item in value.statuses:
                    status_event_id = _build_status_event_id(status_item)
                    event, created = await self.webhook_event_repo.record_if_new(
                        db,
                        provider=WHATSAPP_WEBHOOK_PROVIDER,
                        external_event_id=status_event_id,
                        event_type="status_update",
                        business_id=resolved_business_id,
                        status=WebhookEventStatus.RECEIVED.value,
                    )
                    if not created:
                        duplicate_events += 1
                        continue

                    if resolved_business_id is None:
                        await self.webhook_event_repo.mark_status(
                            db,
                            event_id=event.id,
                            status=WebhookEventStatus.IGNORED.value,
                            error_code="unknown_phone_number_id",
                        )
                        ignored_events += 1
                        continue

                    normalized_status = status_item.status.strip().lower()
                    if normalized_status in VALID_MESSAGE_DELIVERY_STATUSES:
                        await self.message_repo.update_delivery_status_by_external_message_id(
                            db,
                            business_id=resolved_business_id,
                            external_message_id=status_item.id,
                            delivery_status=normalized_status,
                            status_timestamp=_parse_unix_timestamp(status_item.timestamp),
                        )

                    await self.webhook_event_repo.mark_status(
                        db,
                        event_id=event.id,
                        business_id=resolved_business_id,
                        status=WebhookEventStatus.PROCESSED.value,
                    )
                    status_events += 1
                    processed_events += 1

        await db.commit()

        if arq_pool is not None and queued_inbound_events:
            for business_id, event_id, attempt_ts in queued_inbound_events:
                job_id = build_whatsapp_inbound_job_id(event_id, processed_at=attempt_ts)
                try:
                    await arq_pool.enqueue_job(
                        WHATSAPP_INBOUND_TASK_NAME,
                        str(business_id),
                        str(event_id),
                        _job_id=job_id,
                    )
                except Exception as exc:
                    logger.warning(
                        "Failed to enqueue WhatsApp inbound event_id=%s business_id=%s error=%s",
                        event_id,
                        business_id,
                        type(exc).__name__,
                    )

        return WhatsAppWebhookAckResponse(
            status="ok",
            processed_events=processed_events,
            duplicate_events=duplicate_events,
            inbound_message_events=inbound_message_events,
            status_events=status_events,
            ignored_events=ignored_events,
        )


whatsapp_webhook_service = WhatsAppWebhookService()
