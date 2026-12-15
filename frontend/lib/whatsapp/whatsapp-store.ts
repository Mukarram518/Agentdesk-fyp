/**
 * AgentDesk WhatsApp Cloud API Integration Store (Phase 11 Stage 7).
 *
 * Security & Reliability Guarantees:
 * - Never stores access tokens, secrets, or business IDs in browser storage or store state.
 * - Derives active tenant strictly on the backend from authenticated session.
 * - Wipes cached status and discards stale responses on business switch.
 * - Prevents duplicate concurrent connect/disconnect mutations.
 */

import { apiClient, type ApiClient } from "@/lib/api/client";
import { ApiClientError } from "@/lib/api/errors";
import {
  connectWhatsApp as apiConnectWhatsApp,
  disconnectWhatsApp as apiDisconnectWhatsApp,
  getWhatsAppStatus as apiGetWhatsAppStatus,
} from "@/lib/api/whatsapp";
import {
  sanitizeWhatsAppUiError,
  validateWhatsAppConnectDraft,
  type WhatsAppConnectDraft,
  type WhatsAppConnectResponse,
  type WhatsAppDisconnectResponse,
  type WhatsAppIntegrationStatus,
} from "@/types/whatsapp";

export interface WhatsAppIntegrationState {
  status: WhatsAppIntegrationStatus | null;
  isLoadingStatus: boolean;
  isConnecting: boolean;
  isDisconnecting: boolean;
  statusError: string | null;
  statusErrorStatus: number | null;
  actionError: string | null;
  actionErrorStatus: number | null;
  actionSuccess: string | null;
}

export const INITIAL_WHATSAPP_STATE: WhatsAppIntegrationState = Object.freeze({
  status: null,
  isLoadingStatus: false,
  isConnecting: false,
  isDisconnecting: false,
  statusError: null,
  statusErrorStatus: null,
  actionError: null,
  actionErrorStatus: null,
  actionSuccess: null,
});

function extractWhatsAppError(
  error: unknown,
  fallbackMessage: string,
  submittedToken?: string
): { message: string; status: number | null } {
  if (error instanceof ApiClientError) {
    return {
      message: sanitizeWhatsAppUiError(
        error.message || fallbackMessage,
        submittedToken
      ),
      status: error.status ?? null,
    };
  }
  if (error instanceof Error && error.message) {
    return {
      message: sanitizeWhatsAppUiError(error.message, submittedToken),
      status: null,
    };
  }
  return { message: fallbackMessage, status: null };
}

export class WhatsAppStore {
  private readonly client: ApiClient;
  private businessId: string | null;
  private tenantEpoch = 0;
  private state: WhatsAppIntegrationState = INITIAL_WHATSAPP_STATE;
  private listeners = new Set<() => void>();
  private inFlightStatusFetch: Promise<WhatsAppIntegrationStatus | null> | null =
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

  getSnapshot = (): WhatsAppIntegrationState => {
    return this.state;
  };

  getBusinessId = (): string | null => {
    return this.businessId;
  };

  private setState(partial: Partial<WhatsAppIntegrationState>): void {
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
    this.setState({ ...INITIAL_WHATSAPP_STATE });
  };

  reset = (): void => {
    this.businessId = null;
    this.tenantEpoch += 1;
    this.inFlightStatusFetch = null;
    this.setState({ ...INITIAL_WHATSAPP_STATE });
  };

  fetchStatus = async (): Promise<WhatsAppIntegrationStatus | null> => {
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
        const status = await apiGetWhatsAppStatus({ client: this.client });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          status,
          isLoadingStatus: false,
          statusError: null,
          statusErrorStatus: null,
        });
        return status;
      } catch (err: unknown) {
        if (requestEpoch === this.tenantEpoch) {
          const { message, status } = extractWhatsAppError(
            err,
            "Unable to load WhatsApp integration status."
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

  connect = async (
    draft: WhatsAppConnectDraft
  ): Promise<WhatsAppConnectResponse> => {
    if (this.state.isConnecting) {
      throw new Error("A WhatsApp connection request is already in progress.");
    }

    const validation = validateWhatsAppConnectDraft(draft);
    if (validation.error || !validation.payload) {
      const errMessage = validation.error || "Invalid WhatsApp credentials.";
      this.setState({
        actionError: errMessage,
        actionErrorStatus: 422,
        actionSuccess: null,
      });
      throw new Error(errMessage);
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isConnecting: true,
      actionError: null,
      actionErrorStatus: null,
      actionSuccess: null,
    });

    try {
      const response = await apiConnectWhatsApp(validation.payload, {
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return response;
      }

      this.setState({
        isConnecting: false,
        status: {
          connected: Boolean(response.connected),
          is_enabled: Boolean(response.is_enabled),
          has_access_token: Boolean(response.has_access_token),
          phone_number_id: response.phone_number_id,
          waba_id: response.waba_id,
          display_phone_number: response.display_phone_number,
          connected_at: response.connected_at,
          whatsapp_provider: response.whatsapp_provider,
          webhook_configured: this.state.status?.webhook_configured ?? false,
          status_message: "WhatsApp Cloud API is connected and enabled.",
        },
        actionError: null,
        actionErrorStatus: null,
        actionSuccess:
          response.message || "WhatsApp integration connected successfully.",
      });

      await this.fetchStatus();
      return response;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractWhatsAppError(
          err,
          "Unable to verify and connect WhatsApp credentials.",
          draft.accessToken
        );
        this.setState({
          isConnecting: false,
          actionError: message,
          actionErrorStatus: status,
          actionSuccess: null,
        });
      }
      throw err;
    }
  };

  disconnect = async (): Promise<WhatsAppDisconnectResponse> => {
    if (this.state.isDisconnecting) {
      throw new Error("A WhatsApp disconnect request is already in progress.");
    }

    const requestEpoch = this.tenantEpoch;
    this.setState({
      isDisconnecting: true,
      actionError: null,
      actionErrorStatus: null,
      actionSuccess: null,
    });

    try {
      const result = await apiDisconnectWhatsApp({ client: this.client });
      if (requestEpoch !== this.tenantEpoch) {
        return result;
      }

      this.setState({
        isDisconnecting: false,
        status: {
          connected: false,
          is_enabled: false,
          has_access_token: false,
          phone_number_id: this.state.status?.phone_number_id ?? null,
          waba_id: this.state.status?.waba_id ?? null,
          display_phone_number: this.state.status?.display_phone_number ?? null,
          connected_at: null,
          whatsapp_provider: this.state.status?.whatsapp_provider || "mock",
          webhook_configured: this.state.status?.webhook_configured ?? false,
          status_message: "WhatsApp Cloud API is currently disconnected.",
        },
        actionError: null,
        actionErrorStatus: null,
        actionSuccess:
          result.message ||
          "WhatsApp integration disconnected. Existing conversations and message history are preserved.",
      });

      await this.fetchStatus();
      return result;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractWhatsAppError(
          err,
          "Unable to disconnect WhatsApp integration."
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
      this.state.actionSuccess !== null
    ) {
      this.setState({
        actionError: null,
        actionErrorStatus: null,
        actionSuccess: null,
      });
    }
  };
}
