"""Dashboard aggregation service returning real database-backed tenant overview data (Phase 14)."""

from datetime import datetime, timezone
from typing import Callable, Optional
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AgentDeskException
from app.models.agent_config import DEFAULT_LANGUAGE_PRIORITY, DEFAULT_TONE
from app.models.appointment import AppointmentStatus
from app.models.business import Business, DEFAULT_BUSINESS_TIMEZONE
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.lead import LeadScore, LeadStatus
from app.repositories.appointment_repository import (
    AppointmentRepository,
    appointment_repository as default_appointment_repository,
)
from app.repositories.conversation_repository import (
    ConversationRepository,
    conversation_repository as default_conversation_repository,
)
from app.repositories.knowledge_file_repository import (
    KnowledgeFileRepository,
    knowledge_file_repository as default_knowledge_file_repository,
)
from app.repositories.knowledge_repository import (
    KnowledgeRepository,
    knowledge_repository as default_knowledge_repository,
)
from app.repositories.lead_repository import (
    LeadRepository,
    lead_repository as default_lead_repository,
)
from app.schemas.dashboard import (
    DashboardAgentSummary,
    DashboardAppointmentItem,
    DashboardCalendarStatus,
    DashboardChannelsStatus,
    DashboardConversationItem,
    DashboardKnowledgeStatus,
    DashboardLeadItem,
    DashboardOverviewCounts,
    DashboardSetupReadiness,
    DashboardSummaryResponse,
    DashboardVoiceStatus,
    DashboardWebChatStatus,
    DashboardWhatsAppStatus,
)
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)
from app.services.conversation_service import _truncate_preview
from app.services.google_calendar_service import (
    GoogleCalendarService,
    google_calendar_service as default_google_calendar_service,
)
from app.services.whatsapp_integration_service import (
    WhatsAppIntegrationService,
    whatsapp_integration_service as default_whatsapp_integration_service,
)


class DashboardValidationError(ValueError, AgentDeskException):
    """Raised when dashboard aggregation is invoked without valid tenant context."""


def _is_booking_hours_configured(operating_hours: object) -> bool:
    if not isinstance(operating_hours, dict):
        return False
    return any(
        isinstance(day_cfg, dict) and bool(day_cfg.get("is_open"))
        for day_cfg in operating_hours.values()
    )


class DashboardService:
    """Service coordinating tenant-scoped dashboard summary aggregation across domains."""

    def __init__(
        self,
        *,
        conversation_repo: ConversationRepository = default_conversation_repository,
        lead_repo: LeadRepository = default_lead_repository,
        appointment_repo: AppointmentRepository = default_appointment_repository,
        knowledge_repo: KnowledgeRepository = default_knowledge_repository,
        knowledge_file_repo: KnowledgeFileRepository = default_knowledge_file_repository,
        agent_config_svc: AgentConfigService = default_agent_config_service,
        whatsapp_svc: WhatsAppIntegrationService = default_whatsapp_integration_service,
        google_calendar_svc: GoogleCalendarService = default_google_calendar_service,
        settings_provider: Callable[[], Settings] = get_settings,
    ) -> None:
        self.conversation_repo = conversation_repo
        self.lead_repo = lead_repo
        self.appointment_repo = appointment_repo
        self.knowledge_repo = knowledge_repo
        self.knowledge_file_repo = knowledge_file_repo
        self.agent_config_svc = agent_config_svc
        self.whatsapp_svc = whatsapp_svc
        self.google_calendar_svc = google_calendar_svc
        self.settings_provider = settings_provider

    async def get_summary(
        self,
        db: AsyncSession,
        *,
        business: Business,
        now_utc: Optional[datetime] = None,
    ) -> DashboardSummaryResponse:
        """Builds an authenticated, tenant-scoped dashboard overview from real database state."""
        if business is None or not getattr(business, "id", None) or not isinstance(
            business.id, uuid.UUID
        ):
            raise DashboardValidationError("A valid active business is required.")

        business_id = business.id
        effective_now = (
            now_utc.astimezone(timezone.utc)
            if now_utc is not None and now_utc.tzinfo is not None
            else (
                now_utc.replace(tzinfo=timezone.utc)
                if now_utc is not None
                else datetime.now(timezone.utc)
            )
        )
        cfg = self.settings_provider()

        # 1. Conversations counts + latest 5 conversations
        conv_counts = await self.conversation_repo.get_dashboard_counts(
            db, business_id=business_id
        )
        recent_conv_rows, _ = await self.conversation_repo.list_by_business_with_stats(
            db,
            business_id=business_id,
            sort="started_at",
            order="desc",
            limit=5,
            offset=0,
        )

        # 2. Lead counts + latest 5 leads
        lead_counts = await self.lead_repo.get_dashboard_counts(
            db, business_id=business_id
        )
        recent_leads_rows, _ = await self.lead_repo.list_by_business(
            db,
            business_id=business_id,
            sort="created_at",
            order="desc",
            limit=5,
            offset=0,
        )

        # 3. Upcoming active appointments (excluding cancelled, completed, no_show, and past)
        upcoming_appt_rows, upcoming_appt_total = (
            await self.appointment_repo.list_upcoming_for_dashboard(
                db,
                business_id=business_id,
                now_utc=effective_now,
                limit=5,
            )
        )

        # 4. Knowledge readiness counts
        kb_counts = await self.knowledge_repo.get_dashboard_counts(
            db, business_id=business_id
        )
        file_counts = await self.knowledge_file_repo.get_dashboard_counts(
            db, business_id=business_id
        )

        # 5. Agent configuration (read-only; falls back safely to defaults when uninitialized)
        agent_cfg = await self.agent_config_svc.get_config(db, business_id)
        chat_enabled = bool(agent_cfg.chat_enabled) if agent_cfg is not None else True
        lead_enabled = bool(agent_cfg.lead_enabled) if agent_cfg is not None else True
        voice_enabled = bool(agent_cfg.voice_enabled) if agent_cfg is not None else True
        tone = str(agent_cfg.tone) if agent_cfg is not None else DEFAULT_TONE
        language_priority = (
            list(agent_cfg.language_priority or DEFAULT_LANGUAGE_PRIORITY)
            if agent_cfg is not None
            else list(DEFAULT_LANGUAGE_PRIORITY)
        )
        has_custom_greeting = bool(
            agent_cfg is not None and agent_cfg.greeting and agent_cfg.greeting.strip()
        )
        has_custom_voice = bool(
            agent_cfg is not None and agent_cfg.voice_id and agent_cfg.voice_id.strip()
        )

        # 6. Safe channel & integration status via domain services
        wa_status = await self.whatsapp_svc.get_status(db, business_id=business_id)
        gcal_status = await self.google_calendar_svc.get_status(
            db, business_id=business_id, app_settings=cfg
        )

        knowledge_ready = (
            kb_counts["faq_count"] > 0 or file_counts["ready"] > 0
        )
        allowed_origin_count = len(list(getattr(business, "allowed_origins", None) or []))
        active_agents = int(chat_enabled) + int(lead_enabled) + int(voice_enabled)

        return DashboardSummaryResponse(
            business_id=business_id,
            business_name=str(business.name),
            business_timezone=str(
                getattr(business, "timezone", None) or DEFAULT_BUSINESS_TIMEZONE
            ),
            overview=DashboardOverviewCounts(
                total_conversations=conv_counts["total"],
                active_conversations=conv_counts["active"],
                total_leads=lead_counts["total"],
                new_leads=lead_counts["new"],
                hot_leads=lead_counts["hot"],
                upcoming_appointments=upcoming_appt_total,
                active_agents=active_agents,
            ),
            recent_conversations=[
                DashboardConversationItem(
                    id=conv.id,
                    business_id=conv.business_id,
                    channel=ConversationChannel(conv.channel),
                    language=conv.language,
                    status=ConversationStatus(conv.status),
                    started_at=conv.started_at,
                    message_count=msg_count,
                    last_message_preview=_truncate_preview(last_content),
                    last_message_at=last_at,
                )
                for conv, msg_count, last_content, last_at in recent_conv_rows
            ],
            recent_leads=[
                DashboardLeadItem(
                    id=lead.id,
                    business_id=lead.business_id,
                    conversation_id=lead.conversation_id,
                    name=lead.name,
                    contact=lead.contact,
                    need=lead.need,
                    score=LeadScore(lead.score),
                    status=LeadStatus(lead.status),
                    source_channel=ConversationChannel(lead.source_channel),
                    created_at=lead.created_at,
                )
                for lead in recent_leads_rows
            ],
            upcoming_appointments=[
                DashboardAppointmentItem(
                    id=appt.id,
                    business_id=appt.business_id,
                    conversation_id=appt.conversation_id,
                    customer_name=appt.customer_name,
                    customer_phone=appt.customer_phone,
                    customer_email=appt.customer_email,
                    scheduled_at=appt.scheduled_at,
                    duration_minutes=appt.duration_minutes,
                    service=appt.service,
                    status=AppointmentStatus(appt.status),
                )
                for appt in upcoming_appt_rows
            ],
            knowledge=DashboardKnowledgeStatus(
                faq_count=kb_counts["faq_count"],
                document_count=file_counts["total"],
                ready_document_count=file_counts["ready"],
                processing_document_count=file_counts["processing"],
                failed_document_count=file_counts["failed"],
                chunk_count=kb_counts["chunk_count"],
                is_ready=knowledge_ready,
            ),
            agents=DashboardAgentSummary(
                chat_enabled=chat_enabled,
                lead_enabled=lead_enabled,
                voice_enabled=voice_enabled,
                tone=tone,
                language_priority=language_priority,
                has_custom_greeting=has_custom_greeting,
                has_custom_voice=has_custom_voice,
            ),
            channels=DashboardChannelsStatus(
                web_chat=DashboardWebChatStatus(
                    enabled=chat_enabled,
                    allowed_origin_count=allowed_origin_count,
                    conversation_count=conv_counts["web"],
                ),
                whatsapp=DashboardWhatsAppStatus(
                    enabled=bool(wa_status.is_enabled),
                    connected=bool(wa_status.connected),
                    display_phone_number=(
                        wa_status.display_phone_number
                        if wa_status.connected
                        else None
                    ),
                    provider=str(wa_status.whatsapp_provider),
                    conversation_count=conv_counts["whatsapp"],
                ),
                voice=DashboardVoiceStatus(
                    enabled=voice_enabled,
                    stt_provider=str(getattr(cfg, "STT_PROVIDER", "mock") or "mock"),
                    tts_provider=str(getattr(cfg, "TTS_PROVIDER", "mock") or "mock"),
                    has_custom_voice=has_custom_voice,
                    conversation_count=conv_counts["voice"],
                ),
                google_calendar=DashboardCalendarStatus(
                    connected=bool(gcal_status.connected),
                    requires_calendar_selection=bool(
                        gcal_status.requires_calendar_selection
                    ),
                    provider=str(gcal_status.calendar_provider),
                ),
            ),
            setup=DashboardSetupReadiness(
                knowledge_ready=knowledge_ready,
                channel_ready=bool(
                    chat_enabled or (wa_status.connected and wa_status.is_enabled) or voice_enabled
                ),
                agent_configured=agent_cfg is not None,
                booking_hours_configured=_is_booking_hours_configured(
                    getattr(business, "operating_hours", None)
                ),
            ),
            generated_at=effective_now,
        )


dashboard_service = DashboardService()
