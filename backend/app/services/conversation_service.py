"""Conversation History service orchestrating tenant-scoped list, detail, and message reads (Phase 13)."""

from typing import Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AgentDeskException
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.message import MessageDeliveryStatus, MessageRole
from app.repositories.conversation_repository import (
    ConversationRepository,
    conversation_repository as default_conversation_repository,
)
from app.repositories.message_repository import (
    MessageRepository,
    message_repository as default_message_repository,
)
from app.schemas.conversation import (
    ConversationDetailResponse,
    ConversationFilterParams,
    ConversationListResponse,
    ConversationMessageResponse,
    ConversationMessagesResponse,
    ConversationSummaryItem,
)

MAX_PREVIEW_CHARS = 140


class ConversationServiceError(AgentDeskException):
    """Base domain exception for ConversationService operations."""


class ConversationNotFoundError(ConversationServiceError):
    """Raised when a conversation does not exist within the authorized business."""

    def __init__(self, message: str = "Conversation not found.") -> None:
        super().__init__(message, status_code=404)


class ConversationValidationError(ValueError, ConversationServiceError):
    """Raised when conversation query arguments or identifiers are invalid."""


def _truncate_preview(content: Optional[str]) -> Optional[str]:
    if not content:
        return None
    normalized = " ".join(content.split())
    if not normalized:
        return None
    if len(normalized) <= MAX_PREVIEW_CHARS:
        return normalized
    return normalized[: MAX_PREVIEW_CHARS - 3].rstrip() + "..."


def _safe_channel_contact(channel: str, external_contact_id: Optional[str]) -> Optional[str]:
    if channel != ConversationChannel.WHATSAPP.value:
        return None
    if not external_contact_id:
        return None
    cleaned = external_contact_id.strip()
    return cleaned if cleaned else None


def _to_message_response(msg: object) -> ConversationMessageResponse:
    return ConversationMessageResponse(
        id=getattr(msg, "id"),
        conversation_id=getattr(msg, "conversation_id"),
        business_id=getattr(msg, "business_id"),
        role=MessageRole(getattr(msg, "role")),
        content=getattr(msg, "content"),
        reply_to_id=getattr(msg, "reply_to_id", None),
        delivery_status=(
            MessageDeliveryStatus(getattr(msg, "delivery_status"))
            if getattr(msg, "delivery_status", None)
            else None
        ),
        delivery_status_updated_at=getattr(msg, "delivery_status_updated_at", None),
        created_at=getattr(msg, "created_at"),
    )


class ConversationService:
    """Service providing read-only tenant-scoped conversation history operations."""

    def __init__(
        self,
        conversation_repo: ConversationRepository = default_conversation_repository,
        message_repo: MessageRepository = default_message_repository,
    ) -> None:
        self.conversation_repo = conversation_repo
        self.message_repo = message_repo

    @staticmethod
    def _validate_business_id(business_id: uuid.UUID) -> None:
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ConversationValidationError("A valid business_id UUID is required.")

    @staticmethod
    def _validate_conversation_id(conversation_id: uuid.UUID) -> None:
        if not conversation_id or not isinstance(conversation_id, uuid.UUID):
            raise ConversationValidationError("A valid conversation_id UUID is required.")

    async def list_conversations(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        filters: Optional[ConversationFilterParams] = None,
    ) -> ConversationListResponse:
        """Lists filtered, paginated conversations strictly belonging to `business_id`."""
        self._validate_business_id(business_id)
        effective = filters or ConversationFilterParams()

        rows, total = await self.conversation_repo.list_by_business_with_stats(
            db,
            business_id=business_id,
            channel=effective.channel.value if effective.channel else None,
            language=effective.language,
            status=effective.status.value if effective.status else None,
            date_from=effective.date_from,
            date_to=effective.date_to,
            sort=effective.sort.value,
            order=effective.order.value,
            limit=effective.limit,
            offset=effective.offset,
        )

        items = [
            ConversationSummaryItem(
                id=conv.id,
                business_id=conv.business_id,
                channel=ConversationChannel(conv.channel),
                language=conv.language,
                status=ConversationStatus(conv.status),
                started_at=conv.started_at,
                ended_at=conv.ended_at,
                outcome=conv.outcome,
                summary=conv.summary,
                external_contact_id=_safe_channel_contact(conv.channel, conv.external_contact_id),
                message_count=msg_count,
                last_message_preview=_truncate_preview(last_content),
                last_message_at=last_at,
                created_at=conv.created_at,
                updated_at=conv.updated_at,
            )
            for conv, msg_count, last_content, last_at in rows
        ]
        return ConversationListResponse(
            items=items,
            total=total,
            limit=effective.limit,
            offset=effective.offset,
        )

    async def get_conversation_detail(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> ConversationDetailResponse:
        """Retrieves metadata and chronological messages for a tenant-owned conversation."""
        self._validate_business_id(business_id)
        self._validate_conversation_id(conversation_id)

        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise ConversationNotFoundError()

        messages, total_messages = await self.message_repo.list_conversation_messages_paginated(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            limit=500,
            offset=0,
        )

        return ConversationDetailResponse(
            id=conv.id,
            business_id=conv.business_id,
            channel=ConversationChannel(conv.channel),
            language=conv.language,
            status=ConversationStatus(conv.status),
            started_at=conv.started_at,
            ended_at=conv.ended_at,
            outcome=conv.outcome,
            summary=conv.summary,
            external_contact_id=_safe_channel_contact(conv.channel, conv.external_contact_id),
            message_count=total_messages,
            messages=[_to_message_response(m) for m in messages],
            created_at=conv.created_at,
            updated_at=conv.updated_at,
        )

    async def list_conversation_messages(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> ConversationMessagesResponse:
        """Retrieves paginated chronological messages for a verified tenant-owned conversation."""
        self._validate_business_id(business_id)
        self._validate_conversation_id(conversation_id)

        conv = await self.conversation_repo.get_by_id(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
        )
        if conv is None:
            raise ConversationNotFoundError()

        messages, total = await self.message_repo.list_conversation_messages_paginated(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            limit=limit,
            offset=offset,
        )

        return ConversationMessagesResponse(
            conversation_id=conversation_id,
            items=[_to_message_response(m) for m in messages],
            total=total,
            limit=limit,
            offset=offset,
        )


conversation_service = ConversationService()
