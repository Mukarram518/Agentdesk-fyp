/**
 * AgentDesk Conversation History API Helpers (Phase 13).
 * Typed wrappers around `/api/v1/conversations` endpoints.
 */

import { apiClient, type ApiClient } from "./client";
import type {
  ConversationDetail,
  ConversationFilters,
  ConversationListResponse,
  ConversationMessagesResponse,
} from "@/types/conversations";

export async function listConversations(
  filters?: ConversationFilters,
  options: { client?: ApiClient } = {}
): Promise<ConversationListResponse> {
  const client = options.client || apiClient;
  return client.listConversations(filters);
}

export async function getConversation(
  conversationId: string,
  options: { client?: ApiClient } = {}
): Promise<ConversationDetail> {
  const client = options.client || apiClient;
  return client.getConversation(conversationId);
}

export async function getConversationMessages(
  conversationId: string,
  params?: { limit?: number; offset?: number },
  options: { client?: ApiClient } = {}
): Promise<ConversationMessagesResponse> {
  const client = options.client || apiClient;
  return client.getConversationMessages(conversationId, params);
}
