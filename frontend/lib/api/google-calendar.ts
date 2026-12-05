/**
 * AgentDesk Google Calendar Integration API Client Helpers.
 * Wraps `/api/v1/integrations/google-calendar/*` endpoints via `ApiClient`.
 */

import { apiClient, type ApiClient } from "./client";
import type {
  GoogleCalendarConnectResponse,
  GoogleCalendarDisconnectResponse,
  GoogleCalendarListResponse,
  GoogleCalendarSelectPayload,
  GoogleCalendarSelectResponse,
  GoogleCalendarStatus,
} from "@/types/google-calendar";

export async function getGoogleCalendarConnectUrl(
  options: { client?: ApiClient; callbackMode?: "json" | "redirect" } = {}
): Promise<GoogleCalendarConnectResponse> {
  const client = options.client || apiClient;
  return client.getGoogleCalendarConnectUrl({
    callbackMode: options.callbackMode,
  });
}

export async function getGoogleCalendarStatus(
  options: { client?: ApiClient } = {}
): Promise<GoogleCalendarStatus> {
  const client = options.client || apiClient;
  return client.getGoogleCalendarStatus();
}

export async function listGoogleCalendars(
  options: { client?: ApiClient } = {}
): Promise<GoogleCalendarListResponse> {
  const client = options.client || apiClient;
  return client.listGoogleCalendars();
}

export async function selectGoogleCalendar(
  payload: GoogleCalendarSelectPayload,
  options: { client?: ApiClient } = {}
): Promise<GoogleCalendarSelectResponse> {
  const client = options.client || apiClient;
  return client.selectGoogleCalendar(payload);
}

export async function disconnectGoogleCalendar(
  options: { client?: ApiClient } = {}
): Promise<GoogleCalendarDisconnectResponse> {
  const client = options.client || apiClient;
  return client.disconnectGoogleCalendar();
}
