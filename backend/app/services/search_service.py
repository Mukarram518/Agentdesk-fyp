"""Global Search orchestration service for owner-scoped workspace queries (Phase 17 Stage 3)."""

from typing import Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.validators import MAX_SEARCH_QUERY_LENGTH, normalize_search_query
from app.models.conversation import ConversationChannel
from app.models.knowledge import KnowledgeSourceType
from app.repositories.search_repository import (
    SearchRepository,
    search_repository as default_search_repository,
)
from app.schemas.search import (
    GlobalSearchResponse,
    GlobalSearchResultItem,
    SearchEntityType,
)


def _truncate(text: Optional[str], *, max_chars: int = 110) -> Optional[str]:
    if not text:
        return None
    normalized = " ".join(text.split())
    if not normalized:
        return None
    if len(normalized) <= max_chars:
        return normalized
    return normalized[: max_chars - 3].rstrip() + "..."


def _channel_label(channel: str) -> str:
    if channel == ConversationChannel.WHATSAPP.value:
        return "WhatsApp"
    if channel == ConversationChannel.VOICE.value:
        return "Voice"
    return "Web Chat"


class SearchService:
    """Service aggregating safe, tenant-isolated Global Search results across four domains."""

    def __init__(self, search_repo: SearchRepository = default_search_repository) -> None:
        self.search_repo = search_repo

    async def global_search(
        self,
        db: AsyncSession,
        *,
        business_id: uuid.UUID,
        query: str,
        limit: int = 5,
    ) -> GlobalSearchResponse:
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id UUID is required.")
        clean_query = normalize_search_query(
            query,
            min_length=1,
            max_length=MAX_SEARCH_QUERY_LENGTH,
            allow_empty=False,
        )
        assert clean_query is not None
        bounded_limit = max(1, min(int(limit), 20))

        conv_rows = await self.search_repo.search_conversations(
            db,
            business_id=business_id,
            query=clean_query,
            limit=bounded_limit,
        )
        lead_rows = await self.search_repo.search_leads(
            db,
            business_id=business_id,
            query=clean_query,
            limit=bounded_limit,
        )
        appt_rows = await self.search_repo.search_appointments(
            db,
            business_id=business_id,
            query=clean_query,
            limit=bounded_limit,
        )
        kb_rows = await self.search_repo.search_knowledge(
            db,
            business_id=business_id,
            query=clean_query,
            limit=bounded_limit,
        )

        conversations = []
        for conv, linked_lead, snippet in conv_rows:
            channel_name = _channel_label(conv.channel)
            wa_contact = (
                conv.external_contact_id.strip()
                if conv.channel == ConversationChannel.WHATSAPP.value and conv.external_contact_id
                else None
            )
            display_subject = (
                (linked_lead.name if linked_lead and linked_lead.name else None)
                or (linked_lead.contact if linked_lead and linked_lead.contact else None)
                or wa_contact
                or f"{channel_name} conversation"
            )
            subtitle = _truncate(snippet or conv.summary or f"{channel_name} transcript")
            conversations.append(
                GlobalSearchResultItem(
                    entity_type=SearchEntityType.CONVERSATION,
                    id=conv.id,
                    title=display_subject,
                    subtitle=subtitle,
                    badge=channel_name,
                    href=f"/conversations/{conv.id}",
                    timestamp=conv.updated_at,
                )
            )

        leads = [
            GlobalSearchResultItem(
                entity_type=SearchEntityType.LEAD,
                id=lead.id,
                title=lead.name or lead.contact or "Lead inquiry",
                subtitle=_truncate(
                    " — ".join(p for p in [lead.need, lead.contact] if p) or None
                ),
                badge=f"{lead.score.title()} Lead",
                href="/leads",
                timestamp=lead.created_at,
            )
            for lead in lead_rows
        ]

        appointments = [
            GlobalSearchResultItem(
                entity_type=SearchEntityType.APPOINTMENT,
                id=appt.id,
                title=appt.customer_name,
                subtitle=_truncate(
                    " • ".join(
                        p
                        for p in [
                            appt.service or "Appointment",
                            appt.scheduled_at.strftime("%Y-%m-%d %H:%M UTC"),
                        ]
                        if p
                    )
                ),
                badge=appt.status.title(),
                href="/appointments",
                timestamp=appt.scheduled_at,
            )
            for appt in appt_rows
        ]

        knowledge = []
        for entry, filename in kb_rows:
            is_faq = entry.source_type == KnowledgeSourceType.FAQ.value
            title = (
                entry.question
                or entry.section_title
                or filename
                or ("FAQ Entry" if is_faq else "Knowledge Document")
            )
            knowledge.append(
                GlobalSearchResultItem(
                    entity_type=SearchEntityType.KNOWLEDGE,
                    id=entry.id,
                    title=_truncate(title, max_chars=90) or "Knowledge Entry",
                    subtitle=_truncate(entry.answer),
                    badge="FAQ" if is_faq else "Document",
                    href="/knowledge" if is_faq else "/knowledge?tab=documents",
                    timestamp=entry.created_at,
                )
            )

        total = len(conversations) + len(leads) + len(appointments) + len(knowledge)
        return GlobalSearchResponse(
            query=clean_query,
            limit=bounded_limit,
            total=total,
            conversations=conversations,
            leads=leads,
            appointments=appointments,
            knowledge=knowledge,
        )


search_service = SearchService()
