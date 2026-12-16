"""Conversation database repository for managing conversation threads and lifecycle."""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
import uuid

from sqlalchemy import case, exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.validators import build_contains_ilike_pattern
from app.models.appointment import Appointment
from app.models.conversation import (
    Conversation,
    ConversationChannel,
    ConversationStatus,
)
from app.models.lead import Lead
from app.models.message import Message


def _validate_business_id(business_id: uuid.UUID) -> None:
    if not business_id or not isinstance(business_id, uuid.UUID):
        raise ValueError("A valid business_id UUID is required.")


class ConversationRepository:
    """Repository handling persistence operations for Conversation entities."""

    async def create_conversation(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        channel: str = ConversationChannel.WEB.value,
        language: str = "en",
        status: str = ConversationStatus.ACTIVE.value,
        started_at: Optional[datetime] = None,
        external_contact_id: Optional[str] = None,
    ) -> Conversation:
        """Creates and flushes a new conversation record for a business without committing."""
        clean_contact: Optional[str] = None
        if external_contact_id is not None:
            if not isinstance(external_contact_id, str) or not external_contact_id.strip():
                raise ValueError("external_contact_id cannot be empty or whitespace-only.")
            clean_contact = external_contact_id.strip()

        conversation = Conversation(
            business_id=business_id,
            channel=channel.strip() if channel else ConversationChannel.WEB.value,
            language=language.strip().lower() if language else "en",
            status=status.strip() if status else ConversationStatus.ACTIVE.value,
            started_at=started_at or datetime.now(timezone.utc),
            external_contact_id=clean_contact,
        )
        db.add(conversation)
        await db.flush()
        await db.refresh(conversation)
        return conversation

    async def get_active_whatsapp_conversation(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        external_contact_id: str,
    ) -> Optional[Conversation]:
        """Lookup the single active WhatsApp conversation for a tenant and customer contact."""
        if not isinstance(external_contact_id, str) or not external_contact_id.strip():
            return None
        stmt = select(Conversation).where(
            Conversation.business_id == business_id,
            Conversation.channel == ConversationChannel.WHATSAPP.value,
            Conversation.status == ConversationStatus.ACTIVE.value,
            Conversation.external_contact_id == external_contact_id.strip(),
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_or_create_active_whatsapp_conversation(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        external_contact_id: str,
        language: str = "en",
    ) -> Tuple[Conversation, bool]:
        """Safely retrieve or atomically create an active WhatsApp conversation for `(business_id, contact)`."""
        if not isinstance(external_contact_id, str) or not external_contact_id.strip():
            raise ValueError("external_contact_id must be a non-empty string.")
        clean_contact = external_contact_id.strip()

        existing = await self.get_active_whatsapp_conversation(
            db,
            business_id=business_id,
            external_contact_id=clean_contact,
        )
        if existing is not None:
            return existing, False

        try:
            async with db.begin_nested():
                created = await self.create_conversation(
                    db=db,
                    business_id=business_id,
                    channel=ConversationChannel.WHATSAPP.value,
                    language=language,
                    status=ConversationStatus.ACTIVE.value,
                    external_contact_id=clean_contact,
                )
                return created, True
        except IntegrityError:
            existing = await self.get_active_whatsapp_conversation(
                db,
                business_id=business_id,
                external_contact_id=clean_contact,
            )
            if existing is not None:
                return existing, False
            raise

    async def get_by_id(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        include_messages: bool = False,
    ) -> Optional[Conversation]:
        """Fetches a conversation by primary key strictly scoped to the tenant business."""
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.business_id == business_id,
        )
        if include_messages:
            stmt = stmt.options(selectinload(Conversation.messages))
        result = await db.execute(stmt)
        return result.scalar_one_or_none()

    async def update_language(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        language: str,
    ) -> Optional[Conversation]:
        """Updates the conversation language while enforcing tenant isolation."""
        conversation = await self.get_by_id(db, business_id, conversation_id)
        if conversation is None:
            return None

        conversation.language = language.strip().lower()
        await db.flush()
        return conversation

    async def update_status(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        status: str,
    ) -> Optional[Conversation]:
        """Updates the conversation status while enforcing tenant isolation."""
        conversation = await self.get_by_id(db, business_id, conversation_id)
        if conversation is None:
            return None

        conversation.status = status.strip()
        await db.flush()
        return conversation

    async def close_conversation(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        status: str = ConversationStatus.COMPLETED.value,
        outcome: Optional[str] = None,
        summary: Optional[str] = None,
        ended_at: Optional[datetime] = None,
    ) -> Optional[Conversation]:
        """Marks a conversation as ended/closed with outcome and summary, enforcing tenant isolation."""
        conversation = await self.get_by_id(db, business_id, conversation_id)
        if conversation is None:
            return None

        conversation.status = status.strip() if status else ConversationStatus.COMPLETED.value
        conversation.outcome = outcome.strip() if outcome else None
        conversation.summary = summary.strip() if summary else None
        conversation.ended_at = ended_at or datetime.now(timezone.utc)
        await db.flush()
        return conversation

    async def update_conversation(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        language: Optional[str] = None,
        status: Optional[str] = None,
        ended_at: Optional[datetime] = None,
        outcome: Optional[str] = None,
        summary: Optional[str] = None,
    ) -> Optional[Conversation]:
        """Updates arbitrary mutable fields of a conversation while enforcing tenant isolation."""
        conversation = await self.get_by_id(db, business_id, conversation_id)
        if conversation is None:
            return None

        if language is not None:
            conversation.language = language.strip().lower()
        if status is not None:
            conversation.status = status.strip()
        if ended_at is not None:
            conversation.ended_at = ended_at
        if outcome is not None:
            conversation.outcome = outcome.strip() if outcome else None
        if summary is not None:
            conversation.summary = summary.strip() if summary else None

        await db.flush()
        return conversation

    async def get_recent_messages(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        conversation_id: uuid.UUID,
        limit: int = 50,
    ) -> List[Message]:
        """Retrieves bounded recent message history for a conversation in chronological order.

        Tenant Isolation Guarantee:
        Joins with Conversation on Conversation.business_id to ensure that only messages
        belonging to the verified business tenant are ever returned.
        """
        stmt = (
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.business_id == business_id,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
        )
        if limit > 0:
            stmt = stmt.limit(limit)

        result = await db.execute(stmt)
        messages = list(result.scalars().all())
        messages.reverse()  # Chronological order of the most recent N messages
        return messages

    ALLOWED_SORT_COLUMNS: Dict[str, Any] = {
        "started_at": Conversation.started_at,
        "created_at": Conversation.created_at,
        "updated_at": Conversation.updated_at,
    }
    VALID_SORT_ORDERS = frozenset({"asc", "desc"})

    async def list_by_business(
        self,
        db: AsyncSession,
        business_id: uuid.UUID,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> List[Conversation]:
        """Lists conversations belonging to a business with optional filtering and pagination."""
        _validate_business_id(business_id)
        stmt = (
            select(Conversation)
            .where(Conversation.business_id == business_id)
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
        )
        if channel:
            stmt = stmt.where(Conversation.channel == channel)
        if status:
            stmt = stmt.where(Conversation.status == status)
        if limit > 0:
            stmt = stmt.limit(limit)
        if offset > 0:
            stmt = stmt.offset(offset)

        result = await db.execute(stmt)
        return list(result.scalars().all())

    async def list_by_business_with_stats(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        channel: Optional[str] = None,
        language: Optional[str] = None,
        status: Optional[str] = None,
        q: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        sort: str = "started_at",
        order: str = "desc",
        limit: int = 20,
        offset: int = 0,
    ) -> Tuple[List[Tuple[Conversation, int, Optional[str], Optional[datetime]]], int]:
        """Lists tenant conversations with filters, pagination, total count, and message summary stats."""
        _validate_business_id(business_id)
        if limit < 1 or offset < 0:
            raise ValueError("limit must be >= 1 and offset must be >= 0.")
        if date_from is not None and date_to is not None and date_from > date_to:
            raise ValueError("date_from must be less than or equal to date_to.")
        if sort not in self.ALLOWED_SORT_COLUMNS:
            raise ValueError("Unsupported conversation sort field.")
        if order not in self.VALID_SORT_ORDERS:
            raise ValueError("Unsupported conversation sort order.")

        conditions: List[Any] = [Conversation.business_id == business_id]
        if channel is not None:
            conditions.append(Conversation.channel == channel.strip().lower())
        if language is not None:
            conditions.append(Conversation.language == language.strip().lower())
        if status is not None:
            conditions.append(Conversation.status == status.strip().lower())
        if q is not None and q.strip():
            pattern = build_contains_ilike_pattern(q.strip())
            conditions.append(
                or_(
                    Conversation.summary.ilike(pattern, escape="\\"),
                    Conversation.external_contact_id.ilike(pattern, escape="\\"),
                    exists(
                        select(Message.id).where(
                            Message.business_id == business_id,
                            Message.conversation_id == Conversation.id,
                            Message.content.ilike(pattern, escape="\\"),
                        )
                    ),
                    exists(
                        select(Lead.id).where(
                            Lead.business_id == business_id,
                            Lead.conversation_id == Conversation.id,
                            or_(
                                Lead.name.ilike(pattern, escape="\\"),
                                Lead.contact.ilike(pattern, escape="\\"),
                                Lead.need.ilike(pattern, escape="\\"),
                            ),
                        )
                    ),
                    exists(
                        select(Appointment.id).where(
                            Appointment.business_id == business_id,
                            Appointment.conversation_id == Conversation.id,
                            or_(
                                Appointment.customer_name.ilike(pattern, escape="\\"),
                                Appointment.customer_phone.ilike(pattern, escape="\\"),
                                Appointment.customer_email.ilike(pattern, escape="\\"),
                                Appointment.service.ilike(pattern, escape="\\"),
                            ),
                        )
                    ),
                )
            )
        if date_from is not None:
            conditions.append(Conversation.started_at >= date_from)
        if date_to is not None:
            conditions.append(Conversation.started_at <= date_to)

        total = int(
            (await db.scalar(select(func.count(Conversation.id)).where(*conditions))) or 0
        )
        if total == 0:
            return [], 0

        sort_col = self.ALLOWED_SORT_COLUMNS[sort]
        order_clauses = (
            (sort_col.asc(), Conversation.id.asc())
            if order == "asc"
            else (sort_col.desc(), Conversation.id.desc())
        )
        conv_stmt = (
            select(Conversation)
            .where(*conditions)
            .order_by(*order_clauses)
            .limit(limit)
            .offset(offset)
        )
        conversations = list((await db.execute(conv_stmt)).scalars().all())
        if not conversations:
            return [], total

        conv_ids = [conv.id for conv in conversations]
        stats_stmt = (
            select(
                Message.conversation_id,
                func.count(Message.id).label("msg_count"),
                func.max(Message.created_at).label("last_at"),
            )
            .where(
                Message.business_id == business_id,
                Message.conversation_id.in_(conv_ids),
            )
            .group_by(Message.conversation_id)
        )
        stats_rows = (await db.execute(stats_stmt)).all()
        counts_by_conv: Dict[uuid.UUID, int] = {
            row.conversation_id: int(row.msg_count or 0) for row in stats_rows
        }
        last_at_by_conv: Dict[uuid.UUID, Optional[datetime]] = {
            row.conversation_id: row.last_at for row in stats_rows
        }

        # Fetch the most recent message content for each conversation on the current page
        ranked_subq = (
            select(
                Message.conversation_id.label("conversation_id"),
                Message.content.label("content"),
                func.row_number()
                .over(
                    partition_by=Message.conversation_id,
                    order_by=(Message.created_at.desc(), Message.id.desc()),
                )
                .label("rn"),
            )
            .where(
                Message.business_id == business_id,
                Message.conversation_id.in_(conv_ids),
            )
            .subquery()
        )
        latest_msg_stmt = select(ranked_subq.c.conversation_id, ranked_subq.c.content).where(
            ranked_subq.c.rn == 1
        )
        latest_rows = (await db.execute(latest_msg_stmt)).all()
        preview_by_conv: Dict[uuid.UUID, str] = {
            row.conversation_id: row.content for row in latest_rows if row.content
        }

        enriched: List[Tuple[Conversation, int, Optional[str], Optional[datetime]]] = [
            (
                conv,
                counts_by_conv.get(conv.id, 0),
                preview_by_conv.get(conv.id),
                last_at_by_conv.get(conv.id),
            )
            for conv in conversations
        ]
        return enriched, total

    async def get_linked_context_for_conversations(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        conversation_ids: List[uuid.UUID],
    ) -> Tuple[Dict[uuid.UUID, Lead], Dict[uuid.UUID, List[Appointment]]]:
        """Batch-fetches tenant-scoped linked Lead and Appointment records for conversation IDs."""
        _validate_business_id(business_id)
        if not conversation_ids:
            return {}, {}

        leads_stmt = select(Lead).where(
            Lead.business_id == business_id,
            Lead.conversation_id.in_(conversation_ids),
        )
        leads_by_conv: Dict[uuid.UUID, Lead] = {}
        for lead in (await db.execute(leads_stmt)).scalars().all():
            if lead.conversation_id is not None and lead.conversation_id not in leads_by_conv:
                leads_by_conv[lead.conversation_id] = lead

        appts_stmt = (
            select(Appointment)
            .where(
                Appointment.business_id == business_id,
                Appointment.conversation_id.in_(conversation_ids),
            )
            .order_by(Appointment.scheduled_at.desc(), Appointment.id.desc())
        )
        appts_by_conv: Dict[uuid.UUID, List[Appointment]] = {}
        for appt in (await db.execute(appts_stmt)).scalars().all():
            if appt.conversation_id is not None:
                appts_by_conv.setdefault(appt.conversation_id, []).append(appt)

        return leads_by_conv, appts_by_conv

    async def get_dashboard_counts(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
    ) -> Dict[str, int]:
        """Returns tenant-scoped aggregate conversation counts by status and channel."""
        _validate_business_id(business_id)
        stmt = select(
            func.count(Conversation.id).label("total"),
            func.coalesce(
                func.sum(case((Conversation.status == ConversationStatus.ACTIVE.value, 1), else_=0)),
                0,
            ).label("active"),
            func.coalesce(
                func.sum(
                    case((Conversation.status == ConversationStatus.COMPLETED.value, 1), else_=0)
                ),
                0,
            ).label("completed"),
            func.coalesce(
                func.sum(case((Conversation.channel == ConversationChannel.WEB.value, 1), else_=0)),
                0,
            ).label("web"),
            func.coalesce(
                func.sum(
                    case((Conversation.channel == ConversationChannel.WHATSAPP.value, 1), else_=0)
                ),
                0,
            ).label("whatsapp"),
            func.coalesce(
                func.sum(case((Conversation.channel == ConversationChannel.VOICE.value, 1), else_=0)),
                0,
            ).label("voice"),
        ).where(Conversation.business_id == business_id)
        row = (await db.execute(stmt)).one()
        return {
            "total": int(row.total or 0),
            "active": int(row.active or 0),
            "completed": int(row.completed or 0),
            "web": int(row.web or 0),
            "whatsapp": int(row.whatsapp or 0),
            "voice": int(row.voice or 0),
        }


conversation_repository = ConversationRepository()
