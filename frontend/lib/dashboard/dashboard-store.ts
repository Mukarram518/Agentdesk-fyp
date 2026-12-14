/**
 * AgentDesk Owner Dashboard State Store (Phase 14).
 *
 * Guarantees:
 * 1. Tenant isolation via `tenantEpoch` and immediate cache wipe on switch/reset.
 * 2. Defense-in-depth verification that returned `summary.business_id` matches active business.
 * 3. In-flight request deduplication and stale-response discarding.
 * 4. SSR-safe immutable snapshots for React 19 `useSyncExternalStore`.
 */

import type { DashboardSummaryResponse } from "@/types/dashboard";
import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import { getDashboardSummary as apiGetDashboardSummary } from "@/lib/api/dashboard";

export interface DashboardState {
  summary: DashboardSummaryResponse | null;
  isLoading: boolean;
  error: string | null;
  isForbidden: boolean;
  updatedAt: number | null;
}

export const INITIAL_DASHBOARD_STATE: DashboardState = Object.freeze({
  summary: null,
  isLoading: false,
  error: null,
  isForbidden: false,
  updatedAt: null,
});

export function extractDashboardApiErrorMessage(
  error: unknown,
  fallback = "Unable to load your workspace overview right now."
): string {
  if (error instanceof ApiHttpError) {
    if (error.status === 403) {
      return "Only business owners can view workspace overview metrics.";
    }
    if (error.status === 404) {
      return "Active business workspace could not be found.";
    }
    if (error.data && typeof error.data === "object") {
      const payload = error.data as Record<string, unknown>;
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        return payload.detail;
      }
      if (typeof payload.message === "string" && payload.message.trim()) {
        return payload.message;
      }
    }
    return error.message || fallback;
  }
  if (isApiClientError(error) || error instanceof Error) {
    return error.message || fallback;
  }
  return fallback;
}

export interface DashboardStoreOptions {
  client?: ApiClient;
  businessId?: string | null;
}

export class DashboardStore {
  private state: DashboardState;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private inFlightFetch: Promise<DashboardSummaryResponse | null> | null = null;
  private inFlightKey: string | null = null;

  constructor(options: DashboardStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.currentBusinessId =
      options.businessId && options.businessId.trim()
        ? options.businessId.trim()
        : null;
    this.state = INITIAL_DASHBOARD_STATE;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): DashboardState => this.state;

  getServerSnapshot = (): DashboardState => INITIAL_DASHBOARD_STATE;

  getBusinessId(): string | null {
    return this.currentBusinessId;
  }

  getTenantEpoch(): number {
    return this.tenantEpoch;
  }

  private emit(): void {
    for (const listener of this.listeners) {
      listener();
    }
  }

  private setState(partial: Partial<DashboardState>): void {
    this.state = {
      ...this.state,
      ...partial,
    };
    this.emit();
  }

  setBusinessId(businessId: string | null, shouldEmit = true): void {
    const normalized =
      businessId && businessId.trim() ? businessId.trim() : null;
    if (this.currentBusinessId === normalized) {
      return;
    }
    this.tenantEpoch += 1;
    this.currentBusinessId = normalized;
    this.inFlightFetch = null;
    this.inFlightKey = null;
    this.state = { ...INITIAL_DASHBOARD_STATE };
    if (shouldEmit) {
      this.emit();
    }
  }

  reset(): void {
    this.tenantEpoch += 1;
    this.currentBusinessId = null;
    this.inFlightFetch = null;
    this.inFlightKey = null;
    this.state = { ...INITIAL_DASHBOARD_STATE };
    this.emit();
  }

  async fetchSummary(
    options: { force?: boolean } = {}
  ): Promise<DashboardSummaryResponse | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return null;
    }

    const requestEpoch = this.tenantEpoch;
    const dedupeKey = `${targetBusinessId}:${requestEpoch}`;
    if (!options.force && this.inFlightFetch && this.inFlightKey === dedupeKey) {
      return this.inFlightFetch;
    }

    if (!options.force && this.state.summary && !this.state.error) {
      return this.state.summary;
    }

    this.setState({
      isLoading: true,
      error: null,
      isForbidden: false,
    });

    const promise = (async (): Promise<DashboardSummaryResponse | null> => {
      try {
        const result = await apiGetDashboardSummary({ client: this.client });
        if (
          requestEpoch !== this.tenantEpoch ||
          targetBusinessId !== this.currentBusinessId
        ) {
          return null;
        }
        if (result.business_id !== targetBusinessId) {
          this.setState({
            summary: null,
            isLoading: false,
            error: "Unable to verify workspace summary ownership.",
            isForbidden: false,
          });
          return null;
        }
        this.setState({
          summary: result,
          isLoading: false,
          error: null,
          isForbidden: false,
          updatedAt: Date.now(),
        });
        return result;
      } catch (err) {
        if (
          requestEpoch !== this.tenantEpoch ||
          targetBusinessId !== this.currentBusinessId
        ) {
          return null;
        }
        const isForbidden = err instanceof ApiHttpError && err.status === 403;
        this.setState({
          isLoading: false,
          error: extractDashboardApiErrorMessage(err),
          isForbidden,
        });
        return null;
      } finally {
        if (this.inFlightKey === dedupeKey) {
          this.inFlightFetch = null;
          this.inFlightKey = null;
        }
      }
    })();

    this.inFlightKey = dedupeKey;
    this.inFlightFetch = promise;
    return promise;
  }
}
