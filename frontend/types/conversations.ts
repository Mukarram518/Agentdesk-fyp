/**
 * AgentDesk Conversation History Domain Types (Phase 13).
 */

export const CONVERSATION_CHANNELS = ["web", "whatsapp", "voice"] as const;
export type ConversationChannel = (typeof CONVERSATION_CHANNELS)[number];

export const CONVERSATION_STATUSES = [
  "active",
  "completed",
  "abandoned",
  "failed",
] as const;
export type ConversationStatus = (typeof CONVERSATION_STATUSES)[number];

export const CONVERSATION_LANGUAGES = ["en", "ur", "mixed"] as const;
export type ConversationLanguage = (typeof CONVERSATION_LANGUAGES)[number];

export const CONVERSATION_SORT_FIELDS = [
  "started_at",
  "created_at",
  "updated_at",
] as const;
export type ConversationSortField = (typeof CONVERSATION_SORT_FIELDS)[number];

export const CONVERSATION_SORT_ORDERS = ["desc", "asc"] as const;
export type ConversationSortOrder = (typeof CONVERSATION_SORT_ORDERS)[number];

export type ConversationMessageRole = "user" | "assistant";

export type ConversationMessageDeliveryStatus =
  | "pending"
  | "sending"
  | "sent"
  | "delivered"
  | "read"
  | "failed"
  | "ambiguous";

export interface ConversationFilters {
  channel?: ConversationChannel | null;
  language?: ConversationLanguage | null;
  status?: ConversationStatus | null;
  q?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  sort?: ConversationSortField;
  order?: ConversationSortOrder;
  limit?: number;
  offset?: number;
}

export interface ConversationLinkedLead {
  id: string;
  name: string | null;
  contact: string | null;
  need: string | null;
  score: string;
  status: string;
}

export interface ConversationLinkedAppointment {
  id: string;
  customer_name: string;
  service: string | null;
  scheduled_at: string;
  duration_minutes: number;
  status: string;
}

export interface ConversationMessage {
  id: string;
  conversation_id: string;
  business_id: string;
  role: ConversationMessageRole;
  content: string;
  reply_to_id: string | null;
  delivery_status: ConversationMessageDeliveryStatus | null;
  delivery_status_updated_at: string | null;
  created_at: string;
}

export interface ConversationSummary {
  id: string;
  business_id: string;
  channel: ConversationChannel;
  language: string;
  status: ConversationStatus;
  started_at: string;
  ended_at: string | null;
  outcome: string | null;
  summary: string | null;
  external_contact_id: string | null;
  customer_name?: string | null;
  customer_contact?: string | null;
  linked_lead?: ConversationLinkedLead | null;
  linked_appointments?: ConversationLinkedAppointment[];
  message_count: number;
  last_message_preview: string | null;
  last_message_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface ConversationListResponse {
  items: ConversationSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface ConversationDetail {
  id: string;
  business_id: string;
  channel: ConversationChannel;
  language: string;
  status: ConversationStatus;
  started_at: string;
  ended_at: string | null;
  outcome: string | null;
  summary: string | null;
  external_contact_id: string | null;
  customer_name?: string | null;
  customer_contact?: string | null;
  linked_lead?: ConversationLinkedLead | null;
  linked_appointments?: ConversationLinkedAppointment[];
  message_count: number;
  messages: ConversationMessage[];
  created_at: string;
  updated_at: string;
}

export interface ConversationMessagesResponse {
  conversation_id: string;
  items: ConversationMessage[];
  total: number;
  limit: number;
  offset: number;
}
