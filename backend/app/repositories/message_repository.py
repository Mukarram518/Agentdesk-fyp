"""Message database repository for managing individual conversation turns."""

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
import uuid

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation, ConversationChannel
from app.models.message import (
    Message,
    MessageDeliveryStatus,
    MessageRole,
    VALID_MESSAGE_DELIVERY_STATUSES,
)

WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE: int = 20
WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS: int = 30
WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS: int = 120

_DELIVERY_PROGRESS_ORDER = {
    MessageDeliveryStatus.PENDING.value: 0,
    MessageDeliveryStatus.SENDING.value: 0,
    MessageDeliveryStatus.AMBIGUOUS.value: 0,
    MessageDeliveryStatus.SENT.value: 1,
    MessageDeliveryStatus.DELIVERED.value: 2,
    MessageDeliveryStatus.READ.value: 3,
}

_PROTECTED_SUCCESSFUL_DELIVERY_STATES = frozenset(
    {
        MessageDeliveryStatus.DELIVERED.value,
        MessageDeliveryStatus.READ.value,
    }
)


class MessageRepository:
    """Repository handling persistence operations for Message entities."""

    async def create_message(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        request_id: Optional[uuid.UUID] = None,
        business_id: Optional[uuid.UUID] = None,
        reply_to_id: Optional[uuid.UUID] = None,
        external_message_id: Optional[str] = None,
        delivery_status: Optional[str] = None,
    ) -> Message:
        """Creates and flushes a new message record without committing.

        Multi-Tenancy & Integrity Rules:
        - Resolves business_id from conversation if not explicitly provided.
        - Role must be 'user' or 'assistant'.
        - Content must be non-empty text.
        - reply_to_id can only be set on assistant messages.
        - Flushes to session to generate ID and trigger DB checks, but never commits.
        """
        normalized_role = role.strip().lower() if role else ""
        if normalized_role not in (MessageRole.USER.value, MessageRole.ASSISTANT.value):
            raise ValueError(f"Invalid message role '{role}'. Must be 'user' or 'assistant'.")

        normalized_content = content.strip() if content else ""
        if not normalized_content:
            raise ValueError("Message content cannot be empty or whitespace-only.")

        if reply_to_id is not None and normalized_role != MessageRole.ASSISTANT.value:
            raise ValueError("Only assistant messages can have a reply_to_id set.")

        clean_external_id: Optional[str] = None
        if external_message_id is not None:
            if not isinstance(external_message_id, str) or not external_message_id.strip():
                raise ValueError("external_message_id cannot be empty or whitespace-only.")
            clean_external_id = external_message_id.strip()

        clean_delivery_status: Optional[str] = None
        delivery_updated_at: Optional[datetime] = None
        if delivery_status is not None:
            normalized_delivery = delivery_status.strip().lower() if isinstance(delivery_status, str) else ""
            if normalized_delivery not in VALID_MESSAGE_DELIVERY_STATUSES:
                raise ValueError(f"Invalid delivery_status '{delivery_status}'.")
            clean_delivery_status = normalized_delivery
            delivery_updated_at = datetime.now(timezone.utc)

        # Resolve business_id from parent conversation if not explicitly supplied
        effective_business_id = business_id
        if effective_business_id is None:
            stmt = select(Conversation.business_id).where(Conversation.id == conversation_id)
            result = await db.execute(stmt)
            resolved = result.scalar_one_or_none()
            if resolved is None:
                raise ValueError(f"Conversation with id '{conversation_id}' does not exist.")
            effective_business_id = resolved

        message = Message(
            conversation_id=conversation_id,
            business_id=effective_business_id,
            role=normalized_role,
            content=normalized_content,
            request_id=request_id,
            reply_to_id=reply_to_id,
            external_message_id=clean_external_id,
            delivery_status=clean_delivery_status,
            delivery_status_updated_at=delivery_updated_at,
        )
        db.add(message)
        await db.flush()
        await db.refresh(message)
        return message

    async def get_by_id(
        self,
        db: AsyncSession,
        message_id: uuid.UUID,
        conversation_id: Optional[uuid.UUID] = None,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[Message]:
        """Fetches a message by primary key, optionally scoped to a conversation and business."""
        stmt = select(Message).where(Message.id == message_id)
        if conversation_id is not None:
            stmt = stmt.where(Message.conversation_id == conversation_id)
        if business_id is not None:
            stmt = stmt.where(Message.business_id == business_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_business_request_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        request_id: uuid.UUID,
    ) -> Optional[Message]:
        """Retrieves a message strictly scoped to tenant ID and request ID.

        Enforces tenant isolation by never performing an unscoped request-ID lookup.
        """
        stmt = select(Message).where(
            Message.business_id == business_id,
            Message.request_id == request_id,
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_business_external_message_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        external_message_id: str,
    ) -> Optional[Message]:
        """Retrieves an inbound or outbound message strictly scoped to `(business_id, external_message_id)`."""
        if not isinstance(external_message_id, str) or not external_message_id.strip():
            return None
        stmt = select(Message).where(
            Message.business_id == business_id,
            Message.external_message_id == external_message_id.strip(),
        )
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_request_id(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        request_id: uuid.UUID,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[Message]:
        """Fetches a message by conversation_id and request_id, with optional business scoping."""
        stmt = select(Message).where(
            Message.conversation_id == conversation_id,
            Message.request_id == request_id,
        )
        if business_id is not None:
            stmt = stmt.where(Message.business_id == business_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def has_request_id(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        request_id: uuid.UUID,
        business_id: Optional[uuid.UUID] = None,
    ) -> bool:
        """Checks whether a request_id already exists for a conversation."""
        return (await self.get_by_request_id(db, conversation_id, request_id, business_id=business_id)) is not None

    async def get_reply_by_user_message_id(
        self,
        db: AsyncSession,
        user_message_id: uuid.UUID,
        business_id: Optional[uuid.UUID] = None,
    ) -> Optional[Message]:
        """Retrieves the assistant reply linked to a specific user message via reply_to_id."""
        stmt = select(Message).where(
            Message.reply_to_id == user_message_id,
            Message.role == MessageRole.ASSISTANT.value,
        )
        if business_id is not None:
            stmt = stmt.where(Message.business_id == business_id)
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def count_user_messages(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
    ) -> int:
        """Counts persisted user messages within a tenant-scoped conversation."""
        stmt = select(func.count(Message.id)).where(
            Message.business_id == business_id,
            Message.conversation_id == conversation_id,
            Message.role == MessageRole.USER.value,
        )
        return int((await db.execute(stmt)).scalar_one() or 0)

    async def get_messages_for_conversation(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        business_id: Optional[uuid.UUID] = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Message]:
        """Retrieves messages for a conversation in chronological order.

        Enforces tenant isolation by verifying ownership against business_id.
        """
        stmt = select(Message).where(Message.conversation_id == conversation_id)
        if business_id is not None:
            stmt = stmt.where(Message.business_id == business_id)
        stmt = stmt.order_by(Message.created_at.asc(), Message.id.asc())

        if limit is not None and limit > 0:
            stmt = stmt.limit(limit)
        if offset > 0:
            stmt = stmt.offset(offset)

        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def list_conversation_messages_paginated(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[List[Message], int]:
        """Retrieves paginated chronological messages strictly scoped to `business_id` and `conversation_id`."""
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        if not conversation_id or not isinstance(conversation_id, uuid.UUID):
            raise ValueError("A valid conversation_id UUID is required.")
        if limit < 1 or offset < 0:
            raise ValueError("limit must be >= 1 and offset must be >= 0.")

        conditions = (
            Message.business_id == business_id,
            Message.conversation_id == conversation_id,
        )
        total = int((await db.scalar(select(func.count(Message.id)).where(*conditions))) or 0)
        if total == 0:
            return [], 0

        stmt = (
            select(Message)
            .where(*conditions)
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(limit)
            .offset(offset)
        )
        items = list((await db.execute(stmt)).scalars().all())
        return items, total

    async def create_message_idempotent(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        role: str,
        content: str,
        request_id: Optional[uuid.UUID] = None,
        business_id: Optional[uuid.UUID] = None,
        reply_to_id: Optional[uuid.UUID] = None,
    ) -> Tuple[Message, bool]:
        """Creates a message with safe idempotency semantics using database constraints.

        Returns:
            Tuple[Message, bool]: (message, created)
            - If request_id is None: creates the message and returns (message, True).
            - If request_id already exists: returns the existing message and False.
            - If request_id does not exist: creates the message. In the event of a concurrent race
              condition triggering a unique constraint violation on (business_id, request_id),
              the nested transaction (savepoint) cleanly rolls back and retrieves the existing record,
              returning (existing_message, False).
        """
        if request_id is None:
            msg = await self.create_message(
                db=db,
                conversation_id=conversation_id,
                business_id=business_id,
                role=role,
                content=content,
                request_id=None,
                reply_to_id=reply_to_id,
            )
            return msg, True

        # Resolve business_id if not passed
        effective_business_id = business_id
        if effective_business_id is None:
            stmt = select(Conversation.business_id).where(Conversation.id == conversation_id)
            result = await db.execute(stmt)
            effective_business_id = result.scalar_one_or_none()
            if effective_business_id is None:
                raise ValueError(f"Conversation with id '{conversation_id}' does not exist.")

        # 1. Pre-check if record already exists for this tenant
        existing = await self.get_by_business_request_id(db, effective_business_id, request_id)
        if existing is not None:
            return existing, False

        # 2. Attempt creation in nested transaction (savepoint) to safely handle concurrent races
        try:
            async with db.begin_nested():
                msg = await self.create_message(
                    db=db,
                    conversation_id=conversation_id,
                    business_id=effective_business_id,
                    role=role,
                    content=content,
                    request_id=request_id,
                    reply_to_id=reply_to_id,
                )
                return msg, True
        except IntegrityError:
            # Concurrently created by another request with the same request_id
            existing = await self.get_by_business_request_id(db, effective_business_id, request_id)
            if existing is not None:
                return existing, False
            raise

    async def create_assistant_reply_idempotent(
        self,
        db: AsyncSession,
        conversation_id: uuid.UUID,
        business_id: uuid.UUID,
        content: str,
        reply_to_id: uuid.UUID,
        delivery_status: Optional[str] = None,
    ) -> Tuple[Message, bool]:
        """Creates an assistant reply linked to its user message with strict 1-to-1 idempotency.

        Guarantees:
        - Scoped to conversation_id and business_id via composite FK.
        - reply_to_id links directly to the parent user message.
        - Uses a nested transaction (savepoint) to safely catch unique constraint conflicts
          on uq_messages_reply_to_id.
        - If another concurrent transaction already committed or created the reply,
          safely rolls back to savepoint and returns (existing_assistant_message, False).
        - Repository flushes but never commits.

        Returns:
            Tuple[Message, bool]: (assistant_message, created)
        """
        # 1. Pre-check if reply already exists
        existing = await self.get_reply_by_user_message_id(db, reply_to_id)
        if existing is not None:
            return existing, False

        # 2. Attempt creation in nested transaction (savepoint)
        try:
            async with db.begin_nested():
                msg = await self.create_message(
                    db=db,
                    conversation_id=conversation_id,
                    business_id=business_id,
                    role=MessageRole.ASSISTANT.value,
                    content=content,
                    request_id=None,
                    reply_to_id=reply_to_id,
                    delivery_status=delivery_status,
                )
                return msg, True
        except IntegrityError:
            # Concurrently created by another worker
            existing = await self.get_reply_by_user_message_id(db, reply_to_id)
            if existing is not None:
                return existing, False
            raise

    async def create_whatsapp_message_idempotent(
        self,
        db: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        business_id: uuid.UUID,
        role: str,
        content: str,
        external_message_id: str,
        request_id: Optional[uuid.UUID] = None,
        reply_to_id: Optional[uuid.UUID] = None,
        delivery_status: Optional[str] = None,
    ) -> Tuple[Message, bool]:
        """Idempotently persist an inbound or outbound WhatsApp message scoped by `(business_id, external_message_id)`."""
        if not isinstance(external_message_id, str) or not external_message_id.strip():
            raise ValueError("external_message_id must be a non-empty string.")
        clean_external_id = external_message_id.strip()

        existing = await self.get_by_business_external_message_id(
            db,
            business_id=business_id,
            external_message_id=clean_external_id,
        )
        if existing is not None:
            return existing, False

        try:
            async with db.begin_nested():
                msg = await self.create_message(
                    db=db,
                    conversation_id=conversation_id,
                    business_id=business_id,
                    role=role,
                    content=content,
                    request_id=request_id,
                    reply_to_id=reply_to_id,
                    external_message_id=clean_external_id,
                    delivery_status=delivery_status,
                )
                return msg, True
        except IntegrityError:
            existing = await self.get_by_business_external_message_id(
                db,
                business_id=business_id,
                external_message_id=clean_external_id,
            )
            if existing is not None:
                return existing, False
            raise

    async def update_delivery_status_by_external_message_id(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        external_message_id: str,
        delivery_status: str,
        status_timestamp: Optional[datetime] = None,
    ) -> Optional[Message]:
        """Update outbound delivery status strictly scoped to `(business_id, external_message_id)`."""
        if not isinstance(delivery_status, str) or delivery_status.strip().lower() not in VALID_MESSAGE_DELIVERY_STATUSES:
            raise ValueError(f"Invalid delivery_status '{delivery_status}'.")
        clean_status = delivery_status.strip().lower()

        msg = await self.get_by_business_external_message_id(
            db,
            business_id=business_id,
            external_message_id=external_message_id,
        )
        if msg is None:
            return None

        effective_ts = status_timestamp or datetime.now(timezone.utc)
        if effective_ts.tzinfo is None:
            effective_ts = effective_ts.replace(tzinfo=timezone.utc)

        existing_ts = msg.delivery_status_updated_at
        if existing_ts is not None and existing_ts.tzinfo is None:
            existing_ts = existing_ts.replace(tzinfo=timezone.utc)

        # Avoid regressing delivery lifecycle when webhooks arrive out of order or with clock skew
        if (
            clean_status == MessageDeliveryStatus.FAILED.value
            and msg.delivery_status in _PROTECTED_SUCCESSFUL_DELIVERY_STATES
        ):
            return msg
        if (
            msg.delivery_status == MessageDeliveryStatus.FAILED.value
            and clean_status in (
                MessageDeliveryStatus.PENDING.value,
                MessageDeliveryStatus.SENDING.value,
                MessageDeliveryStatus.SENT.value,
            )
        ):
            return msg

        if msg.delivery_status in _DELIVERY_PROGRESS_ORDER and clean_status in _DELIVERY_PROGRESS_ORDER:
            existing_rank = _DELIVERY_PROGRESS_ORDER[msg.delivery_status]
            incoming_rank = _DELIVERY_PROGRESS_ORDER[clean_status]
            if incoming_rank < existing_rank:
                return msg
            if (
                incoming_rank == existing_rank
                and status_timestamp is not None
                and existing_ts is not None
                and effective_ts < existing_ts
            ):
                return msg
        elif (
            status_timestamp is not None
            and existing_ts is not None
            and effective_ts < existing_ts
        ):
            return msg

        msg.delivery_status = clean_status
        msg.delivery_status_updated_at = effective_ts
        await db.flush()
        await db.refresh(msg)
        return msg

    async def claim_outbound_whatsapp_message(
        self,
        db: AsyncSession,
        *,
        message_id: uuid.UUID,
        business_id: uuid.UUID,
        claimed_at: Optional[datetime] = None,
    ) -> Optional[Message]:
        """Atomically transition a pending WhatsApp assistant message `pending -> sending`."""
        claim_ts = claimed_at or datetime.now(timezone.utc)
        eligible_conv_subq = select(Conversation.id).where(
            Conversation.id == Message.conversation_id,
            Conversation.business_id == business_id,
            Conversation.channel == ConversationChannel.WHATSAPP.value,
        )
        stmt = (
            update(Message)
            .where(
                Message.id == message_id,
                Message.business_id == business_id,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status == MessageDeliveryStatus.PENDING.value,
                Message.external_message_id.is_(None),
                eligible_conv_subq.exists(),
            )
            .values(
                delivery_status=MessageDeliveryStatus.SENDING.value,
                delivery_status_updated_at=claim_ts,
            )
            .returning(Message)
            .execution_options(populate_existing=True)
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return row

    async def mark_outbound_sent(
        self,
        db: AsyncSession,
        *,
        message_id: uuid.UUID,
        business_id: uuid.UUID,
        external_message_id: str,
        sent_at: Optional[datetime] = None,
    ) -> Optional[Message]:
        """Record Meta `wamid` and transition `sending -> sent` scoped strictly to `(message_id, business_id)`."""
        if not isinstance(external_message_id, str) or not external_message_id.strip():
            raise ValueError("external_message_id must be a non-empty string.")
        clean_wamid = external_message_id.strip()
        effective_ts = sent_at or datetime.now(timezone.utc)

        stmt = (
            update(Message)
            .where(
                Message.id == message_id,
                Message.business_id == business_id,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status.in_(
                    (
                        MessageDeliveryStatus.SENDING.value,
                        MessageDeliveryStatus.AMBIGUOUS.value,
                    )
                ),
            )
            .values(
                external_message_id=clean_wamid,
                delivery_status=MessageDeliveryStatus.SENT.value,
                delivery_status_updated_at=effective_ts,
            )
            .returning(Message)
            .execution_options(populate_existing=True)
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return row

    async def release_sending_to_pending(
        self,
        db: AsyncSession,
        *,
        message_id: uuid.UUID,
        business_id: uuid.UUID,
        updated_at: Optional[datetime] = None,
    ) -> Optional[Message]:
        """Revert `sending -> pending` ONLY after a confirmed pre-submission retryable error."""
        effective_ts = updated_at or datetime.now(timezone.utc)
        stmt = (
            update(Message)
            .where(
                Message.id == message_id,
                Message.business_id == business_id,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status == MessageDeliveryStatus.SENDING.value,
                Message.external_message_id.is_(None),
            )
            .values(
                delivery_status=MessageDeliveryStatus.PENDING.value,
                delivery_status_updated_at=effective_ts,
            )
            .returning(Message)
            .execution_options(populate_existing=True)
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return row

    async def mark_outbound_outcome(
        self,
        db: AsyncSession,
        *,
        message_id: uuid.UUID,
        business_id: uuid.UUID,
        delivery_status: str,
        external_message_id: Optional[str] = None,
        updated_at: Optional[datetime] = None,
    ) -> Optional[Message]:
        """Transition a `sending` (or `pending`) outbound message to `failed` or `ambiguous`."""
        if delivery_status not in (
            MessageDeliveryStatus.FAILED.value,
            MessageDeliveryStatus.AMBIGUOUS.value,
        ):
            raise ValueError(
                f"mark_outbound_outcome only accepts 'failed' or 'ambiguous', got '{delivery_status}'."
            )
        effective_ts = updated_at or datetime.now(timezone.utc)
        values: dict[str, object] = {
            "delivery_status": delivery_status,
            "delivery_status_updated_at": effective_ts,
        }
        if external_message_id is not None and external_message_id.strip():
            values["external_message_id"] = external_message_id.strip()

        stmt = (
            update(Message)
            .where(
                Message.id == message_id,
                Message.business_id == business_id,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status.in_(
                    (
                        MessageDeliveryStatus.SENDING.value,
                        MessageDeliveryStatus.PENDING.value,
                    )
                ),
            )
            .values(**values)
            .returning(Message)
            .execution_options(populate_existing=True)
        )
        row = (await db.execute(stmt)).scalar_one_or_none()
        await db.flush()
        return row

    async def list_pending_outbound_whatsapp_messages(
        self,
        db: AsyncSession,
        *,
        now: Optional[datetime] = None,
        stale_after_seconds: int = WHATSAPP_OUTBOUND_PENDING_STALE_SECONDS,
        batch_size: int = WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE,
    ) -> List[Message]:
        """Return bounded stale `pending` WhatsApp assistant replies eligible for recovery."""
        reference_now = now or datetime.now(timezone.utc)
        stale_before = reference_now - timedelta(seconds=max(0, stale_after_seconds))
        effective_limit = max(1, min(int(batch_size), 100))
        effective_ts = func.coalesce(Message.delivery_status_updated_at, Message.created_at)

        stmt = (
            select(Message)
            .join(
                Conversation,
                (Conversation.id == Message.conversation_id)
                & (Conversation.business_id == Message.business_id),
            )
            .where(
                Conversation.channel == ConversationChannel.WHATSAPP.value,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status == MessageDeliveryStatus.PENDING.value,
                Message.external_message_id.is_(None),
                effective_ts <= stale_before,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(effective_limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def recover_stale_sending_messages_to_ambiguous(
        self,
        db: AsyncSession,
        *,
        now: Optional[datetime] = None,
        stale_sending_seconds: int = WHATSAPP_OUTBOUND_SENDING_STALE_SECONDS,
        batch_size: int = WHATSAPP_OUTBOUND_RECOVERY_BATCH_SIZE,
    ) -> int:
        """Move stale `sending` WhatsApp messages to `ambiguous` (never `pending`) after worker crashes."""
        reference_now = now or datetime.now(timezone.utc)
        stale_before = reference_now - timedelta(seconds=max(0, stale_sending_seconds))
        effective_limit = max(1, min(int(batch_size), 100))
        effective_ts = func.coalesce(Message.delivery_status_updated_at, Message.created_at)

        candidate_ids_stmt = (
            select(Message.id)
            .join(
                Conversation,
                (Conversation.id == Message.conversation_id)
                & (Conversation.business_id == Message.business_id),
            )
            .where(
                Conversation.channel == ConversationChannel.WHATSAPP.value,
                Message.role == MessageRole.ASSISTANT.value,
                Message.delivery_status == MessageDeliveryStatus.SENDING.value,
                effective_ts <= stale_before,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(effective_limit)
        )
        candidate_ids = list((await db.execute(candidate_ids_stmt)).scalars().all())
        if not candidate_ids:
            return 0

        upd = (
            update(Message)
            .where(
                Message.id.in_(candidate_ids),
                Message.delivery_status == MessageDeliveryStatus.SENDING.value,
            )
            .values(
                delivery_status=MessageDeliveryStatus.AMBIGUOUS.value,
                delivery_status_updated_at=reference_now,
            )
        )
        result = await db.execute(upd)
        await db.flush()
        return int(result.rowcount or 0)


message_repository = MessageRepository()
