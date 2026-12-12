/**
 * AgentDesk WhatsApp Integration API Client Helpers.
 * Wraps `/api/v1/integrations/whatsapp/*` endpoints via `ApiClient`.
 */

import { apiClient, type ApiClient } from "./client";
import type {
  WhatsAppConnectPayload,
  WhatsAppConnectResponse,
  WhatsAppDisconnectResponse,
  WhatsAppIntegrationStatus,
} from "@/types/whatsapp";

export async function getWhatsAppStatus(
  options: { client?: ApiClient } = {}
): Promise<WhatsAppIntegrationStatus> {
  const client = options.client || apiClient;
  return client.getWhatsAppStatus();
}

export async function connectWhatsApp(
  payload: WhatsAppConnectPayload,
  options: { client?: ApiClient } = {}
): Promise<WhatsAppConnectResponse> {
  const client = options.client || apiClient;
  return client.connectWhatsApp(payload);
}

export async function disconnectWhatsApp(
  options: { client?: ApiClient } = {}
): Promise<WhatsAppDisconnectResponse> {
  const client = options.client || apiClient;
  return client.disconnectWhatsApp();
}
