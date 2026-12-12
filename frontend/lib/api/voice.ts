/**
 * Voice Simulator API helpers & WebSocket URL builder (Phase 12 Stage 4).
 */

import { apiClient, type ApiClient } from "@/lib/api/client";
import type {
  VoiceSessionCreateRequest,
  VoiceSessionCreateResponse,
} from "@/types/voice";

export async function createVoiceSession(
  payload?: VoiceSessionCreateRequest,
  client: ApiClient = apiClient
): Promise<VoiceSessionCreateResponse> {
  return client.createVoiceSession(payload);
}

/**
 * Construct a WebSocket URL (ws:// or wss://) from the configured API base URL
 * without placing secrets in browser storage or hardcoding hostnames.
 */
export function buildVoiceWebSocketUrl(
  baseUrl: string,
  wsPath: string,
  wsToken: string
): string {
  const normalizedBase = baseUrl.replace(/\/+$/, "");
  let wsBase: string;
  if (normalizedBase.startsWith("https://")) {
    wsBase = `wss://${normalizedBase.slice("https://".length)}`;
  } else if (normalizedBase.startsWith("http://")) {
    wsBase = `ws://${normalizedBase.slice("http://".length)}`;
  } else {
    wsBase = normalizedBase;
  }
  const cleanPath = wsPath.startsWith("/") ? wsPath : `/${wsPath}`;
  const separator = cleanPath.includes("?") ? "&" : "?";
  return `${wsBase}${cleanPath}${separator}token=${encodeURIComponent(wsToken)}`;
}
