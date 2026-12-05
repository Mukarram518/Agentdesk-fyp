/**
 * AgentDesk Google Calendar Integration Types.
 * Strictly mirrors backend FastAPI schemas in `backend/app/schemas/google_calendar.py`.
 * Never stores OAuth tokens, client secrets, or client-controlled business IDs.
 */

export interface GoogleCalendarConnectResponse {
  authorization_url: string;
  expires_in_seconds: number;
}

export interface GoogleCalendarStatus {
  connected: boolean;
  account_email: string | null;
  selected_calendar_id: string | null;
  selected_calendar_name: string | null;
  calendar_provider: string;
  requires_calendar_selection: boolean;
  status_message: string | null;
}

export interface GoogleCalendarItem {
  id: string;
  summary: string;
  primary: boolean;
  time_zone: string | null;
  access_role: string | null;
}

export interface GoogleCalendarListResponse {
  calendars: GoogleCalendarItem[];
  selected_calendar_id: string | null;
}

export interface GoogleCalendarSelectPayload {
  calendar_id: string;
}

export interface GoogleCalendarSelectResponse {
  connected: boolean;
  account_email: string | null;
  selected_calendar_id: string;
  selected_calendar_name: string;
}

export interface GoogleCalendarDisconnectResponse {
  connected: boolean;
  disconnected: boolean;
  message: string;
}

const READ_ONLY_CALENDAR_ROLES = new Set(["reader", "freeBusyReader"]);

export function isWritableCalendarRole(accessRole?: string | null): boolean {
  if (!accessRole) {
    return true;
  }
  return !READ_ONLY_CALENDAR_ROLES.has(accessRole);
}

export function formatCalendarAccessRole(accessRole?: string | null): string {
  switch (accessRole) {
    case "owner":
      return "Owner";
    case "writer":
      return "Read & Write";
    case "reader":
      return "Read-Only";
    case "freeBusyReader":
      return "Free/Busy Only";
    default:
      return "Accessible";
  }
}

export function mapGoogleCalendarCallbackReason(reason?: string | null): string {
  switch (reason) {
    case "consent_denied":
      return "Google Calendar connection was cancelled or denied.";
    case "missing_refresh_token":
      return "Google did not grant offline calendar access. Please retry and approve calendar permissions.";
    case "owner_unauthorized":
      return "Only active business owners can connect Google Calendar.";
    case "state_user_mismatch":
      return "Calendar authorization did not match your signed-in account.";
    case "invalid_state":
    case "missing_state":
      return "The Google Calendar authorization session expired or was already used. Please try connecting again.";
    case "unverified_email":
      return "Your selected Google account email is not verified.";
    default:
      return "Unable to complete Google Calendar connection. Please try again.";
  }
}
