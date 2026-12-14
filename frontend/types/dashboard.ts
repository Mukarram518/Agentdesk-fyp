/**
 * AgentDesk Owner Dashboard Summary Domain Types (Phase 14).
 */

import type { AppointmentStatus } from "./appointments";
import type { ConversationChannel, ConversationStatus } from "./conversations";
import type { LeadScore, LeadStatus } from "./leads";

export interface DashboardOverviewCounts {
  total_conversations: number;
  active_conversations: number;
  total_leads: number;
  new_leads: number;
  hot_leads: number;
  upcoming_appointments: number;
  active_agents: number;
}

export interface DashboardConversationItem {
  id: string;
  business_id: string;
  channel: ConversationChannel;
  language: string;
  status: ConversationStatus;
  started_at: string;
  message_count: number;
  last_message_preview: string | null;
  last_message_at: string | null;
}

export interface DashboardLeadItem {
  id: string;
  business_id: string;
  conversation_id: string | null;
  name: string | null;
  contact: string | null;
  need: string | null;
  score: LeadScore;
  status: LeadStatus;
  source_channel: ConversationChannel;
  created_at: string;
}

export interface DashboardAppointmentItem {
  id: string;
  business_id: string;
  conversation_id: string | null;
  customer_name: string;
  customer_phone: string | null;
  customer_email: string | null;
  scheduled_at: string;
  duration_minutes: number;
  service: string | null;
  status: AppointmentStatus;
}

export interface DashboardKnowledgeStatus {
  faq_count: number;
  document_count: number;
  ready_document_count: number;
  processing_document_count: number;
  failed_document_count: number;
  chunk_count: number;
  is_ready: boolean;
}

export interface DashboardAgentSummary {
  chat_enabled: boolean;
  lead_enabled: boolean;
  voice_enabled: boolean;
  tone: string;
  language_priority: string[];
  has_custom_greeting: boolean;
  has_custom_voice: boolean;
}

export interface DashboardWebChatStatus {
  enabled: boolean;
  allowed_origin_count: number;
  conversation_count: number;
}

export interface DashboardWhatsAppStatus {
  enabled: boolean;
  connected: boolean;
  display_phone_number: string | null;
  provider: string;
  conversation_count: number;
}

export interface DashboardVoiceStatus {
  enabled: boolean;
  stt_provider: string;
  tts_provider: string;
  has_custom_voice: boolean;
  conversation_count: number;
}

export interface DashboardCalendarStatus {
  connected: boolean;
  requires_calendar_selection: boolean;
  provider: string;
}

export interface DashboardChannelsStatus {
  web_chat: DashboardWebChatStatus;
  whatsapp: DashboardWhatsAppStatus;
  voice: DashboardVoiceStatus;
  google_calendar: DashboardCalendarStatus;
}

export interface DashboardSetupReadiness {
  knowledge_ready: boolean;
  channel_ready: boolean;
  agent_configured: boolean;
  booking_hours_configured: boolean;
}

export interface DashboardSummaryResponse {
  business_id: string;
  business_name: string;
  business_timezone: string;
  overview: DashboardOverviewCounts;
  recent_conversations: DashboardConversationItem[];
  recent_leads: DashboardLeadItem[];
  upcoming_appointments: DashboardAppointmentItem[];
  knowledge: DashboardKnowledgeStatus;
  agents: DashboardAgentSummary;
  channels: DashboardChannelsStatus;
  setup: DashboardSetupReadiness;
  generated_at: string;
}
