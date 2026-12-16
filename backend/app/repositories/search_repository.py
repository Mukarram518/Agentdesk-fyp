"""Tenant-scoped repository executing global keyword search across business entities (Phase 17 Stage 3)."""

from typing import Dict, List, Optional, Tuple
import uuid

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.validators import build_contains_ilike_pattern
from app.models.appointment import Appointment
from app.models.conversation import Conversation
from app.models.knowledge import KnowledgeBaseEntry
from app.models.knowledge_file import KnowledgeFile
from app.models.lead import Lead
from app.models.message import Message


def _validate_business_id(business_id: uuid.UUID) -> None:
    if not business_id or not isinstance(business_id, uuid.UUID):
        raise ValueError("A valid business_id UUID is required.")


class SearchRepository:
    """Executes strictly business-scoped ILIKE search queries with escaped wildcards."""

    async def search_conversations(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> List[Tuple[Conversation, Optional[Lead], Optional[str]]]:
        """Searches tenant conversations by summary, channel contact, linked lead/appointment, or message content."""
        _validate_business_id(business_id)
        pattern = build_contains_ilike_pattern(query)

        msg_match = exists(
            select(Message.id).where(
                Message.business_id == business_id,
                Message.conversation_id == Conversation.id,
                Message.content.ilike(pattern, escape="\\"),
            )
        )
        lead_match = exists(
            select(Lead.id).where(
                Lead.business_id == business_id,
                Lead.conversation_id == Conversation.id,
                or_(
                    Lead.name.ilike(pattern, escape="\\"),
                    Lead.contact.ilike(pattern, escape="\\"),
                    Lead.need.ilike(pattern, escape="\\"),
                ),
            )
        )
        appt_match = exists(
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
        )

        stmt = (
            select(Conversation)
            .where(
                Conversation.business_id == business_id,
                or_(
                    Conversation.summary.ilike(pattern, escape="\\"),
                    Conversation.external_contact_id.ilike(pattern, escape="\\"),
                    msg_match,
                    lead_match,
                    appt_match,
                ),
            )
            .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
            .limit(limit)
        )
        conversations = list((await db.execute(stmt)).scalars().all())
        if not conversations:
            return []

        conv_ids = [c.id for c in conversations]
        leads_stmt = select(Lead).where(
            Lead.business_id == business_id,
            Lead.conversation_id.in_(conv_ids),
        )
        leads_by_conv: Dict[uuid.UUID, Lead] = {
            lead.conversation_id: lead
            for lead in (await db.execute(leads_stmt)).scalars().all()
            if lead.conversation_id is not None
        }

        # Fetch matching or latest message snippet per matched conversation
        snippet_stmt = (
            select(Message.conversation_id, Message.content)
            .where(
                Message.business_id == business_id,
                Message.conversation_id.in_(conv_ids),
                Message.content.ilike(pattern, escape="\\"),
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
        )
        snippet_by_conv: Dict[uuid.UUID, str] = {}
        for row in (await db.execute(snippet_stmt)).all():
            if row.conversation_id not in snippet_by_conv and row.content:
                snippet_by_conv[row.conversation_id] = row.content

        return [
            (conv, leads_by_conv.get(conv.id), snippet_by_conv.get(conv.id))
            for conv in conversations
        ]

    async def search_leads(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> List[Lead]:
        """Searches tenant-scoped leads by name, contact, or need."""
        _validate_business_id(business_id)
        pattern = build_contains_ilike_pattern(query)
        stmt = (
            select(Lead)
            .where(
                Lead.business_id == business_id,
                or_(
                    Lead.name.ilike(pattern, escape="\\"),
                    Lead.contact.ilike(pattern, escape="\\"),
                    Lead.need.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(Lead.created_at.desc(), Lead.id.desc())
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def search_appointments(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> List[Appointment]:
        """Searches tenant-scoped appointments by customer info or service."""
        _validate_business_id(business_id)
        pattern = build_contains_ilike_pattern(query)
        stmt = (
            select(Appointment)
            .where(
                Appointment.business_id == business_id,
                or_(
                    Appointment.customer_name.ilike(pattern, escape="\\"),
                    Appointment.customer_phone.ilike(pattern, escape="\\"),
                    Appointment.customer_email.ilike(pattern, escape="\\"),
                    Appointment.service.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(Appointment.scheduled_at.desc(), Appointment.id.desc())
            .limit(limit)
        )
        return list((await db.execute(stmt)).scalars().all())

    async def search_knowledge(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> List[Tuple[KnowledgeBaseEntry, Optional[str]]]:
        """Searches tenant-scoped FAQs and indexed knowledge document chunks."""
        _validate_business_id(business_id)
        pattern = build_contains_ilike_pattern(query)
        stmt = (
            select(KnowledgeBaseEntry, KnowledgeFile.filename)
            .outerjoin(
                KnowledgeFile,
                and_(
                    KnowledgeFile.id == KnowledgeBaseEntry.source_file_id,
                    KnowledgeFile.business_id == business_id,
                ),
            )
            .where(
                KnowledgeBaseEntry.business_id == business_id,
                or_(
                    KnowledgeBaseEntry.question.ilike(pattern, escape="\\"),
                    KnowledgeBaseEntry.answer.ilike(pattern, escape="\\"),
                    KnowledgeBaseEntry.section_title.ilike(pattern, escape="\\"),
                    KnowledgeFile.filename.ilike(pattern, escape="\\"),
                ),
            )
            .order_by(KnowledgeBaseEntry.created_at.desc(), KnowledgeBaseEntry.id.desc())
            .limit(limit)
        )
        rows = (await db.execute(stmt)).all()
        return [(row[0], row[1]) for row in rows]


search_repository = SearchRepository()
