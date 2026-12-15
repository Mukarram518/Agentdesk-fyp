/**
 * AgentDesk Google Calendar Integration State Store (Phase 10 Step 6).
 *
 * Security & Reliability Guarantees:
 * - Never stores OAuth tokens, secrets, or business IDs in browser storage.
 * - Derives active tenant strictly on the backend from session cookies/tokens.
 * - Wipes cached status/calendars and discards stale responses on business switch.
 * - Prevents duplicate concurrent connect / select / disconnect mutations.
 */

import type {
  GoogleCalendarDisconnectResponse,
  GoogleCalendarItem,
  GoogleCalendarListResponse,
  GoogleCalendarSelectResponse,
  GoogleCalendarStatus,
} from "@/types/google-calendar";
import { apiClient, type ApiClient } from "@/lib/api/client";
import {
  disconnectGoogleCalendar as apiDisconnectGoogleCalendar,
  getGoogleCalendarConnectUrl as apiGetGoogleCalendarConnectUrl,
  getGoogleCalendarStatus as apiGetGoogleCalendarStatus,
  listGoogleCalendars as apiListGoogleCalendars,
  selectGoogleCalendar as apiSelectGoogleCalendar,
} from "@/lib/api/google-calendar";
import { extractAppointmentApiError } from "./appointment-store";

export interface GoogleCalendarState {
  status: GoogleCalendarStatus | null;
  calendars: GoogleCalendarItem[];
  isLoadingStatus: boolean;
  isLoadingCalendars: boolean;
  isConnecting: boolean;
  isSelecting: boolean;
  isDisconnecting: boolean;
  statusError: string | null;
  statusErrorStatus: number | null;
  calendarsError: string | null;
  calendarsErrorStatus: number | null;
  actionError: string | null;
  actionErrorStatus: number | null;
  actionSuccess: string | null;
}

export const INITIAL_GOOGLE_CALENDAR_STATE: GoogleCalendarState = Object.freeze({
  status: null,
  calendars: Object.freeze([]) as unknown as GoogleCalendarItem[],
  isLoadingStatus: false,
  isLoadingCalendars: false,
  isConnecting: false,
  isSelecting: false,
  isDisconnecting: false,
  statusError: null,
  statusErrorStatus: null,
  calendarsError: null,
  calendarsErrorStatus: null,
  actionError: null,
  actionErrorStatus: null,
  actionSuccess: null,
});

function validateGoogleAuthRedirectUrl(rawUrl: string): string {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new Error("Received an invalid Google authorization URL.");
  }
  if (parsed.protocol !== "https:" || parsed.hostname !== "accounts.google.com") {
    throw new Error("Received an untrusted Google authorization URL.");
  }
  return parsed.toString();
}

export class GoogleCalendarStore {
  private readonly client: ApiClient;
  private businessId: string | null;
  private tenantEpoch = 0;
  private state: GoogleCalendarState = INITIAL_GOOGLE_CALENDAR_STATE;
  private listeners = new Set<() => void>();
  private inFlightStatusFetch: Promise<GoogleCalendarStatus | null> | null = null;
  private inFlightCalendarsFetch: Promise<GoogleCalendarListResponse | null> | null =
    null;

  constructor(
    options: {
      client?: ApiClient;
      businessId?: string | null;
    } = {}
  ) {
    this.client = options.client || apiClient;
    this.businessId = options.businessId ?? null;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): GoogleCalendarState => {
    return this.state;
  };

  getBusinessId = (): string | null => {
    return this.businessId;
  };

  private setState(partial: Partial<GoogleCalendarState>): void {
    this.state = {
      ...this.state,
      ...partial,
    };
    for (const listener of this.listeners) {
      listener();
    }
  }

  setBusinessId = (nextBusinessId: string | null): void => {
    if (nextBusinessId === this.businessId) {
      return;
    }
    this.businessId = nextBusinessId;
    this.tenantEpoch += 1;
    this.inFlightStatusFetch = null;
    this.inFlightCalendarsFetch = null;
    this.setState({ ...INITIAL_GOOGLE_CALENDAR_STATE });
  };

  reset = (): void => {
    this.businessId = null;
    this.tenantEpoch += 1;
    this.inFlightStatusFetch = null;
    this.inFlightCalendarsFetch = null;
    this.setState({ ...INITIAL_GOOGLE_CALENDAR_STATE });
  };

  fetchStatus = async (options?: {
    loadCalendarsIfConnected?: boolean;
  }): Promise<GoogleCalendarStatus | null> => {
    if (this.inFlightStatusFetch) {
      return this.inFlightStatusFetch;
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isLoadingStatus: true,
      statusError: null,
      statusErrorStatus: null,
    });

    const promise = (async () => {
      try {
        const status = await apiGetGoogleCalendarStatus({
          client: this.client,
        });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          status,
          calendars: status.connected ? this.state.calendars : [],
          isLoadingStatus: false,
          statusError: null,
          statusErrorStatus: null,
        });
        if (status.connected && options?.loadCalendarsIfConnected) {
          void this.fetchCalendars().catch(() => {
            // Calendars error surfaced via calendarsError without breaking status card
          });
        }
        return status;
      } catch (err: unknown) {
        if (requestEpoch === this.tenantEpoch) {
          const { message, status } = extractAppointmentApiError(
            err,
            "Unable to load Google Calendar status."
          );
          this.setState({
            isLoadingStatus: false,
            statusError: message,
            statusErrorStatus: status,
          });
        }
        return null;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightStatusFetch = null;
        }
      }
    })();

    this.inFlightStatusFetch = promise;
    return promise;
  };

  fetchCalendars = async (): Promise<GoogleCalendarListResponse | null> => {
    if (this.inFlightCalendarsFetch) {
      return this.inFlightCalendarsFetch;
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isLoadingCalendars: true,
      calendarsError: null,
      calendarsErrorStatus: null,
    });

    const promise = (async () => {
      try {
        const response = await apiListGoogleCalendars({
          client: this.client,
        });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          calendars: response.calendars,
          isLoadingCalendars: false,
          calendarsError: null,
          calendarsErrorStatus: null,
        });
        return response;
      } catch (err: unknown) {
        if (requestEpoch === this.tenantEpoch) {
          const { message, status } = extractAppointmentApiError(
            err,
            "Unable to load Google calendars."
          );
          this.setState({
            isLoadingCalendars: false,
            calendarsError: message,
            calendarsErrorStatus: status,
          });
        }
        return null;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightCalendarsFetch = null;
        }
      }
    })();

    this.inFlightCalendarsFetch = promise;
    return promise;
  };

  startConnect = async (
    redirectFn?: (url: string) => void
  ): Promise<string | null> => {
    if (this.state.isConnecting) {
      return null;
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isConnecting: true,
      actionError: null,
      actionErrorStatus: null,
      actionSuccess: null,
    });

    try {
      const res = await apiGetGoogleCalendarConnectUrl({
        client: this.client,
        callbackMode: "redirect",
      });
      if (requestEpoch !== this.tenantEpoch) {
        return null;
      }
      const safeUrl = validateGoogleAuthRedirectUrl(res.authorization_url);
      if (redirectFn) {
        redirectFn(safeUrl);
      } else if (typeof window !== "undefined") {
        window.location.assign(safeUrl);
      }
      this.setState({ isConnecting: false });
      return safeUrl;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Unable to initiate Google Calendar connection."
        );
        this.setState({
          isConnecting: false,
          actionError: message,
          actionErrorStatus: status,
        });
      }
      return null;
    }
  };

  selectCalendar = async (
    calendarId: string
  ): Promise<GoogleCalendarSelectResponse> => {
    if (this.state.isSelecting) {
      throw new Error("A calendar selection update is already in progress.");
    }

    const cleanedId = calendarId.trim();
    if (!cleanedId) {
      const msg = "Please select a calendar.";
      this.setState({
        actionError: msg,
        actionErrorStatus: 400,
        actionSuccess: null,
      });
      throw new Error(msg);
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isSelecting: true,
      actionError: null,
      actionErrorStatus: null,
      actionSuccess: null,
    });

    try {
      const selected = await apiSelectGoogleCalendar(
        { calendar_id: cleanedId },
        { client: this.client }
      );
      if (requestEpoch !== this.tenantEpoch) {
        return selected;
      }

      this.setState({
        isSelecting: false,
        status: this.state.status
          ? {
              ...this.state.status,
              connected: true,
              account_email:
                selected.account_email ?? this.state.status.account_email,
              selected_calendar_id: selected.selected_calendar_id,
              selected_calendar_name: selected.selected_calendar_name,
              requires_calendar_selection: false,
              status_message: "Connected and calendar selected.",
            }
          : null,
        actionError: null,
        actionErrorStatus: null,
        actionSuccess: `Selected calendar "${selected.selected_calendar_name}" saved.`,
      });

      await this.fetchStatus();
      return selected;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Unable to save selected Google Calendar."
        );
        this.setState({
          isSelecting: false,
          actionError: message,
          actionErrorStatus: status,
          actionSuccess: null,
        });
      }
      throw err;
    }
  };

  disconnect = async (): Promise<GoogleCalendarDisconnectResponse> => {
    if (this.state.isDisconnecting) {
      throw new Error("A Google Calendar disconnect is already in progress.");
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isDisconnecting: true,
      actionError: null,
      actionErrorStatus: null,
      actionSuccess: null,
    });

    try {
      const result = await apiDisconnectGoogleCalendar({
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return result;
      }

      this.setState({
        isDisconnecting: false,
        calendars: [],
        calendarsError: null,
        calendarsErrorStatus: null,
        status: {
          connected: false,
          account_email: null,
          selected_calendar_id: null,
          selected_calendar_name: null,
          calendar_provider: this.state.status?.calendar_provider || "mock",
          requires_calendar_selection: false,
          status_message:
            "Not connected. Appointments operate in local-only mode.",
        },
        actionError: null,
        actionErrorStatus: null,
        actionSuccess:
          result.message ||
          "Google Calendar disconnected. Existing local appointments are preserved.",
      });

      await this.fetchStatus();
      return result;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Unable to disconnect Google Calendar."
        );
        this.setState({
          isDisconnecting: false,
          actionError: message,
          actionErrorStatus: status,
          actionSuccess: null,
        });
      }
      throw err;
    }
  };

  clearFeedback = (): void => {
    if (
      this.state.actionError !== null ||
      this.state.actionSuccess !== null ||
      this.state.calendarsError !== null
    ) {
      this.setState({
        actionError: null,
        actionErrorStatus: null,
        actionSuccess: null,
        calendarsError: null,
        calendarsErrorStatus: null,
      });
    }
  };
}
