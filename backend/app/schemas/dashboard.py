"""Pydantic response schemas for Phase 14 Owner Dashboard Summary API."""

from datetime import datetime
from typing import List, Optional
import uuid

from pydantic import BaseModel, ConfigDict, Field

from app.models.appointment import AppointmentStatus
from app.models.conversation import ConversationChannel, ConversationStatus
from app.models.lead import LeadScore, LeadStatus


class DashboardOverviewCounts(BaseModel):
    """High-level tenant-scoped overview metrics for the owner dashboard."""

    model_config = ConfigDict(extra="forbid")

    total_conversations: int = 0
    active_conversations: int = 0
    total_leads: int = 0
    new_leads: int = 0
    hot_leads: int = 0
    upcoming_appointments: int = 0
    active_agents: int = 0


class DashboardConversationItem(BaseModel):
    """Safe recent conversation item for dashboard overview cards."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    channel: ConversationChannel
    language: str
    status: ConversationStatus
    started_at: datetime
    message_count: int = 0
    last_message_preview: Optional[str] = None
    last_message_at: Optional[datetime] = None


class DashboardLeadItem(BaseModel):
    """Safe recent lead item for dashboard overview cards."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    conversation_id: Optional[uuid.UUID] = None
    name: Optional[str] = None
    contact: Optional[str] = None
    need: Optional[str] = None
    score: LeadScore
    status: LeadStatus
    source_channel: ConversationChannel
    created_at: datetime


class DashboardAppointmentItem(BaseModel):
    """Safe upcoming active appointment item for dashboard overview cards."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    business_id: uuid.UUID
    conversation_id: Optional[uuid.UUID] = None
    customer_name: str
    customer_phone: Optional[str] = None
    customer_email: Optional[str] = None
    scheduled_at: datetime
    duration_minutes: int
    service: Optional[str] = None
    status: AppointmentStatus


class DashboardKnowledgeStatus(BaseModel):
    """Knowledge base FAQ and uploaded document readiness counts."""

    model_config = ConfigDict(extra="forbid")

    faq_count: int = 0
    document_count: int = 0
    ready_document_count: int = 0
    processing_document_count: int = 0
    failed_document_count: int = 0
    chunk_count: int = 0
    is_ready: bool = False


class DashboardAgentSummary(BaseModel):
    """Safe summary of tenant AI agent enablement and configuration."""

    model_config = ConfigDict(extra="forbid")

    chat_enabled: bool = True
    lead_enabled: bool = True
    voice_enabled: bool = True
    tone: str
    language_priority: List[str] = Field(default_factory=list)
    has_custom_greeting: bool = False
    has_custom_voice: bool = False


class DashboardWebChatStatus(BaseModel):
    """Safe Web Chat channel status without exposing widget secrets."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    allowed_origin_count: int = 0
    conversation_count: int = 0


class DashboardWhatsAppStatus(BaseModel):
    """Safe WhatsApp channel status without exposing tokens, phone IDs, or WABA secrets."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    connected: bool = False
    display_phone_number: Optional[str] = None
    provider: str = "mock"
    conversation_count: int = 0


class DashboardVoiceStatus(BaseModel):
    """Safe Voice Simulator channel status without exposing STT/TTS provider keys."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    stt_provider: str = "mock"
    tts_provider: str = "mock"
    has_custom_voice: bool = False
    conversation_count: int = 0


class DashboardCalendarStatus(BaseModel):
    """Safe Google Calendar integration readiness status without OAuth secrets."""

    model_config = ConfigDict(extra="forbid")

    connected: bool = False
    requires_calendar_selection: bool = False
    provider: str = "mock"


class DashboardChannelsStatus(BaseModel):
    """Aggregated safe channel & integration status for the business."""

    model_config = ConfigDict(extra="forbid")

    web_chat: DashboardWebChatStatus
    whatsapp: DashboardWhatsAppStatus
    voice: DashboardVoiceStatus
    google_calendar: DashboardCalendarStatus


class DashboardSetupReadiness(BaseModel):
    """Real database-backed onboarding and workspace readiness indicators."""

    model_config = ConfigDict(extra="forbid")

    knowledge_ready: bool = False
    channel_ready: bool = False
    agent_configured: bool = False
    booking_hours_configured: bool = False


class DashboardSummaryResponse(BaseModel):
    """Aggregated tenant-scoped Phase 14 Owner Dashboard response."""

    model_config = ConfigDict(extra="forbid")

    business_id: uuid.UUID
    business_name: str
    business_timezone: str
    overview: DashboardOverviewCounts
    recent_conversations: List[DashboardConversationItem] = Field(default_factory=list)
    recent_leads: List[DashboardLeadItem] = Field(default_factory=list)
    upcoming_appointments: List[DashboardAppointmentItem] = Field(default_factory=list)
    knowledge: DashboardKnowledgeStatus
    agents: DashboardAgentSummary
    channels: DashboardChannelsStatus
    setup: DashboardSetupReadiness
    generated_at: datetime


__all__ = [
    "DashboardAgentSummary",
    "DashboardAppointmentItem",
    "DashboardCalendarStatus",
    "DashboardChannelsStatus",
    "DashboardConversationItem",
    "DashboardKnowledgeStatus",
    "DashboardLeadItem",
    "DashboardOverviewCounts",
    "DashboardSetupReadiness",
    "DashboardSummaryResponse",
    "DashboardVoiceStatus",
    "DashboardWebChatStatus",
    "DashboardWhatsAppStatus",
]
