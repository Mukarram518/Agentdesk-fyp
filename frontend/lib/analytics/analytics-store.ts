/**
 * AgentDesk Owner Analytics State Store (Phase 15).
 *
 * Guarantees:
 * 1. Tenant isolation via `tenantEpoch` and immediate cache wipe on switch/reset.
 * 2. Defense-in-depth verification that returned `business_id` matches active business.
 * 3. Deterministic query keys by `(businessId, date_from, date_to)`.
 * 4. In-flight request deduplication and stale-response discarding.
 * 5. SSR-safe immutable snapshots for React 19 `useSyncExternalStore`.
 */

import type {
  AnalyticsBundle,
  AnalyticsDatePreset,
  AnalyticsDateRangeParams,
} from "@/types/analytics";
import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import {
  getAnalyticsIntents,
  getAnalyticsSummary,
  getAnalyticsTimeseries,
} from "@/lib/api/analytics";

export const MAX_ANALYTICS_RANGE_DAYS = 365;

export interface AnalyticsQueryEntry {
  data: AnalyticsBundle | null;
  isLoading: boolean;
  error: string | null;
  isForbidden: boolean;
  updatedAt: number | null;
}

export interface AnalyticsState {
  queries: Record<string, AnalyticsQueryEntry>;
}

export const INITIAL_ANALYTICS_STATE: AnalyticsState = Object.freeze({
  queries: Object.freeze({}),
});

export function formatCalendarDateInTimeZone(
  date: Date,
  timeZone?: string | null
): string {
  try {
    if (timeZone && timeZone.trim()) {
      return new Intl.DateTimeFormat("en-CA", {
        timeZone: timeZone.trim(),
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
      }).format(date);
    }
  } catch {
    // Fall back to local calendar date if IANA timezone string is invalid
  }
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

export function buildPresetDateRange(
  preset: Exclude<AnalyticsDatePreset, "custom">,
  now: Date = new Date(),
  timeZone?: string | null
): { date_from: string; date_to: string } {
  const days = preset === "7d" ? 7 : preset === "90d" ? 90 : 30;
  const endIso = formatCalendarDateInTimeZone(now, timeZone);
  const [yy, mm, dd] = endIso.split("-").map(Number);
  const startUtc = new Date(Date.UTC(yy, mm - 1, dd - (days - 1)));
  const startIso = startUtc.toISOString().slice(0, 10);
  return { date_from: startIso, date_to: endIso };
}

export function validateAnalyticsDateRange(
  dateFrom: string | null | undefined,
  dateTo: string | null | undefined
): string | null {
  if (!dateFrom && !dateTo) return null;
  if (!dateFrom || !dateTo) {
    return "Select both a start date and an end date.";
  }
  if (dateFrom > dateTo) {
    return "Start date must be on or before end date.";
  }
  const startMs = Date.parse(`${dateFrom}T00:00:00Z`);
  const endMs = Date.parse(`${dateTo}T00:00:00Z`);
  if (Number.isNaN(startMs) || Number.isNaN(endMs)) {
    return "Enter valid calendar dates.";
  }
  const days = Math.floor((endMs - startMs) / 86_400_000) + 1;
  if (days > MAX_ANALYTICS_RANGE_DAYS) {
    return `Date range cannot exceed ${MAX_ANALYTICS_RANGE_DAYS} days.`;
  }
  return null;
}

export function buildAnalyticsQueryKey(
  businessId: string | null | undefined,
  params?: AnalyticsDateRangeParams
): string {
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  const fromVal = params?.date_from?.trim() || "default";
  const toVal = params?.date_to?.trim() || "default";
  return `analytics:${scopedBiz}:${fromVal}:${toVal}`;
}

export function extractAnalyticsApiErrorMessage(
  error: unknown,
  fallback = "Unable to load analytics data right now."
): string {
  if (error instanceof ApiHttpError) {
    if (error.status === 403) {
      return "Only business owners can view workspace analytics.";
    }
    if (error.status === 404) {
      return "Active business workspace could not be found.";
    }
    if ((error.status ?? 0) >= 500) {
      return "Unable to load analytics right now. Please try again.";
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

export interface AnalyticsStoreOptions {
  client?: ApiClient;
  businessId?: string | null;
}

export class AnalyticsStore {
  private state: AnalyticsState;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private inFlight = new Map<string, Promise<AnalyticsBundle | null>>();

  constructor(options: AnalyticsStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.currentBusinessId =
      options.businessId && options.businessId.trim()
        ? options.businessId.trim()
        : null;
    this.state = INITIAL_ANALYTICS_STATE;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): AnalyticsState => this.state;

  getServerSnapshot = (): AnalyticsState => INITIAL_ANALYTICS_STATE;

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

  private setQueryEntry(key: string, entry: AnalyticsQueryEntry): void {
    this.state = {
      queries: {
        ...this.state.queries,
        [key]: entry,
      },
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
    this.inFlight.clear();
    this.state = { queries: {} };
    if (shouldEmit) {
      this.emit();
    }
  }

  reset(): void {
    this.tenantEpoch += 1;
    this.currentBusinessId = null;
    this.inFlight.clear();
    this.state = { queries: {} };
    this.emit();
  }

  async fetchAnalytics(
    params?: AnalyticsDateRangeParams,
    options: { force?: boolean } = {}
  ): Promise<AnalyticsBundle | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return null;
    }

    const queryKey = buildAnalyticsQueryKey(targetBusinessId, params);
    const requestEpoch = this.tenantEpoch;
    const existingEntry = this.state.queries[queryKey];

    if (!options.force) {
      const pending = this.inFlight.get(queryKey);
      if (pending) {
        return pending;
      }
      if (existingEntry?.data && !existingEntry.error) {
        return existingEntry.data;
      }
    }

    this.setQueryEntry(queryKey, {
      data: existingEntry?.data ?? null,
      isLoading: true,
      error: null,
      isForbidden: false,
      updatedAt: existingEntry?.updatedAt ?? null,
    });

    const promise = (async (): Promise<AnalyticsBundle | null> => {
      try {
        const [summary, timeseries, intents] = await Promise.all([
          getAnalyticsSummary(params, { client: this.client }),
          getAnalyticsTimeseries(params, { client: this.client }),
          getAnalyticsIntents(
            { ...params, limit: 10 },
            { client: this.client }
          ),
        ]);

        if (
          requestEpoch !== this.tenantEpoch ||
          targetBusinessId !== this.currentBusinessId
        ) {
          return null;
        }

        if (
          summary.business_id !== targetBusinessId ||
          timeseries.business_id !== targetBusinessId ||
          intents.business_id !== targetBusinessId
        ) {
          this.setQueryEntry(queryKey, {
            data: null,
            isLoading: false,
            error: "Unable to verify workspace analytics ownership.",
            isForbidden: false,
            updatedAt: null,
          });
          return null;
        }

        const bundle: AnalyticsBundle = { summary, timeseries, intents };
        this.setQueryEntry(queryKey, {
          data: bundle,
          isLoading: false,
          error: null,
          isForbidden: false,
          updatedAt: Date.now(),
        });
        return bundle;
      } catch (err) {
        if (
          requestEpoch !== this.tenantEpoch ||
          targetBusinessId !== this.currentBusinessId
        ) {
          return null;
        }
        const isForbidden = err instanceof ApiHttpError && err.status === 403;
        this.setQueryEntry(queryKey, {
          data: existingEntry?.data ?? null,
          isLoading: false,
          error: extractAnalyticsApiErrorMessage(err),
          isForbidden,
          updatedAt: existingEntry?.updatedAt ?? null,
        });
        return null;
      }
    })();

    this.inFlight.set(queryKey, promise);
    return promise.finally(() => {
      if (this.inFlight.get(queryKey) === promise) {
        this.inFlight.delete(queryKey);
      }
    });
  }
}
