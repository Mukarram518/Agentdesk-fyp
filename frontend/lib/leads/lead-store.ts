/**
 * AgentDesk Lead State Store.
 * Observable, tenant-scoped state store managing Lead Inbox lists, single-lead
 * details, status mutations, cache invalidation, and CSV export state.
 *
 * Guarantees:
 * 1. Business-tenant isolation (wipes caches and increments epoch on switch/logout).
 * 2. Deterministic query keys incorporating filters, allowlisted sort, and pagination.
 * 3. In-flight request deduplication and stale-response protection.
 * 4. Automatic query patching + invalidation/refresh after status mutations.
 * 5. SSR-safe cached snapshots for React 19 `useSyncExternalStore`.
 */

import type {
  Lead,
  LeadExportParameters,
  LeadExportResult,
  LeadFilters,
  LeadListResponse,
  LeadSortField,
  LeadStatus,
  LeadStatusUpdate,
  LeadScore,
  SortOrder,
} from "@/types/leads";
import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import {
  exportLeads as apiExportLeads,
  getLead as apiGetLead,
  getLeads as apiGetLeads,
  updateLeadStatus as apiUpdateLeadStatus,
} from "@/lib/api/leads";

export interface NormalizedLeadFilters {
  status: LeadStatus | null;
  score: LeadScore | null;
  date_from: string | null;
  date_to: string | null;
  sort: LeadSortField;
  order: SortOrder;
  limit: number;
  offset: number;
}

export const DEFAULT_LEAD_FILTERS: Readonly<NormalizedLeadFilters> = Object.freeze({
  status: null,
  score: null,
  date_from: null,
  date_to: null,
  sort: "created_at",
  order: "desc",
  limit: 50,
  offset: 0,
});

export interface LeadListCacheEntry {
  data: LeadListResponse | null;
  isLoading: boolean;
  error: string | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface LeadDetailCacheEntry {
  data: Lead | null;
  isLoading: boolean;
  error: string | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface LeadState {
  listQueries: Record<string, LeadListCacheEntry>;
  detailQueries: Record<string, LeadDetailCacheEntry>;
  activeListQueryKey: string | null;
  activeFilters: NormalizedLeadFilters;
  isMutating: boolean;
  mutatingLeadId: string | null;
  mutationError: string | null;
  isExporting: boolean;
  exportError: string | null;
}

export const INITIAL_LEAD_STATE: LeadState = Object.freeze({
  listQueries: Object.freeze({}),
  detailQueries: Object.freeze({}),
  activeListQueryKey: null,
  activeFilters: DEFAULT_LEAD_FILTERS,
  isMutating: false,
  mutatingLeadId: null,
  mutationError: null,
  isExporting: false,
  exportError: null,
});

/**
 * Normalizes optional LeadFilters to canonical defaults matching backend LeadFilterParams.
 */
export function normalizeLeadFilters(filters?: LeadFilters): NormalizedLeadFilters {
  return {
    status: filters?.status ?? null,
    score: filters?.score ?? null,
    date_from: filters?.date_from ?? null,
    date_to: filters?.date_to ?? null,
    sort: filters?.sort ?? "created_at",
    order: filters?.order ?? "desc",
    limit: filters?.limit ?? 50,
    offset: filters?.offset ?? 0,
  };
}

/**
 * Converts NormalizedLeadFilters to clean query parameters (omitting null defaults when unset).
 */
export function toApiLeadFilters(filters: NormalizedLeadFilters): LeadFilters {
  const result: LeadFilters = {
    sort: filters.sort,
    order: filters.order,
    limit: filters.limit,
    offset: filters.offset,
  };
  if (filters.status) {
    result.status = filters.status;
  }
  if (filters.score) {
    result.score = filters.score;
  }
  if (filters.date_from) {
    result.date_from = filters.date_from;
  }
  if (filters.date_to) {
    result.date_to = filters.date_to;
  }
  return result;
}

/**
 * Builds a deterministic, tenant-scoped query key capturing filters, sort, and pagination.
 */
export function buildLeadListQueryKey(
  businessId: string | null | undefined,
  filters?: LeadFilters
): string {
  const normalized = normalizeLeadFilters(filters);
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  return `leads:${scopedBiz}:list:${JSON.stringify([
    normalized.status,
    normalized.score,
    normalized.date_from,
    normalized.date_to,
    normalized.sort,
    normalized.order,
    normalized.limit,
    normalized.offset,
  ])}`;
}

/**
 * Builds a deterministic, tenant-scoped query key for a single lead detail query.
 */
export function buildLeadDetailQueryKey(
  businessId: string | null | undefined,
  leadId: string | null | undefined
): string {
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  const scopedLead = leadId && leadId.trim() ? leadId.trim() : "none";
  return `leads:${scopedBiz}:detail:${scopedLead}`;
}

/**
 * Extracts a safe, user-readable message from API errors or exceptions.
 */
export function extractLeadApiErrorMessage(
  error: unknown,
  fallback = "Unable to complete the lead request."
): string {
  if (error instanceof ApiHttpError) {
    if (error.data && typeof error.data === "object") {
      const payload = error.data as Record<string, unknown>;
      if (typeof payload.detail === "string") {
        return payload.detail;
      }
      if (Array.isArray(payload.detail) && payload.detail.length > 0) {
        const first = payload.detail[0];
        if (first && typeof first === "object" && "msg" in first) {
          return String(first.msg);
        }
      }
      if (typeof payload.message === "string") {
        return payload.message;
      }
    }
    return error.message || fallback;
  }
  if (isApiClientError(error) || error instanceof Error) {
    return error.message;
  }
  return fallback;
}

export interface LeadStoreOptions {
  client?: ApiClient;
  businessId?: string | null;
}

export class LeadStore {
  private state: LeadState;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private inFlightListFetches = new Map<string, Promise<LeadListResponse | null>>();
  private inFlightDetailFetches = new Map<string, Promise<Lead | null>>();

  constructor(options: LeadStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.state = INITIAL_LEAD_STATE;
    this.currentBusinessId = options.businessId ?? null;
  }

  getSnapshot = (): LeadState => {
    return this.state;
  };

  getServerSnapshot = (): LeadState => {
    return INITIAL_LEAD_STATE;
  };

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private setState(partial: Partial<LeadState>): void {
    this.state = { ...this.state, ...partial };
    for (const listener of this.listeners) {
      listener();
    }
  }

  getBusinessId(): string | null {
    return this.currentBusinessId;
  }

  /**
   * Switches active business tenant and clears cached lead state to prevent leakage.
   */
  setBusinessId(newBusinessId: string | null, autoFetch = false): void {
    if (this.currentBusinessId === newBusinessId) {
      return;
    }

    this.tenantEpoch += 1;
    this.currentBusinessId = newBusinessId;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();

    this.setState({
      ...INITIAL_LEAD_STATE,
    });

    if (autoFetch && newBusinessId) {
      void this.fetchLeads(DEFAULT_LEAD_FILTERS).catch(() => {});
    }
  }

  setActiveFilters = (filters?: LeadFilters): string => {
    const normalized = normalizeLeadFilters(filters);
    const queryKey = buildLeadListQueryKey(this.currentBusinessId, normalized);
    this.setState({
      activeFilters: normalized,
      activeListQueryKey: queryKey,
    });
    return queryKey;
  };

  /**
   * Fetches paginated leads for a filter/sort key, deduplicating concurrent calls.
   */
  fetchLeads = async (
    filters?: LeadFilters,
    options: { force?: boolean } = {}
  ): Promise<LeadListResponse | null> => {
    if (!this.currentBusinessId) {
      return null;
    }

    const { force = false } = options;
    const normalized = normalizeLeadFilters(filters ?? this.state.activeFilters);
    const queryKey = buildLeadListQueryKey(this.currentBusinessId, normalized);

    this.setState({
      activeFilters: normalized,
      activeListQueryKey: queryKey,
    });

    if (!force) {
      const existingInFlight = this.inFlightListFetches.get(queryKey);
      if (existingInFlight) {
        return existingInFlight;
      }

      const cached = this.state.listQueries[queryKey];
      if (cached && cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prevEntry = this.state.listQueries[queryKey];

    this.setState({
      listQueries: {
        ...this.state.listQueries,
        [queryKey]: {
          data: prevEntry?.data ?? null,
          isLoading: true,
          error: null,
          isStale: prevEntry?.isStale ?? false,
          updatedAt: prevEntry?.updatedAt ?? null,
        },
      },
    });

    const promise = (async (): Promise<LeadListResponse | null> => {
      try {
        const response = await apiGetLeads(toApiLeadFilters(normalized), {
          client: this.client,
        });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          listQueries: {
            ...this.state.listQueries,
            [queryKey]: {
              data: response,
              isLoading: false,
              error: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return response;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const message = extractLeadApiErrorMessage(err, "Failed to load leads.");
        const currentEntry = this.state.listQueries[queryKey];
        this.setState({
          listQueries: {
            ...this.state.listQueries,
            [queryKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: message,
              isStale: currentEntry?.isStale ?? false,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        return null;
      } finally {
        this.inFlightListFetches.delete(queryKey);
      }
    })();

    this.inFlightListFetches.set(queryKey, promise);
    return promise;
  };

  /**
   * Fetches one lead by ID within the current business context.
   */
  fetchLead = async (
    leadId: string,
    options: { force?: boolean } = {}
  ): Promise<Lead | null> => {
    const cleanId = leadId.trim();
    if (!this.currentBusinessId || !cleanId) {
      return null;
    }

    const { force = false } = options;
    const queryKey = buildLeadDetailQueryKey(this.currentBusinessId, cleanId);

    if (!force) {
      const existingInFlight = this.inFlightDetailFetches.get(queryKey);
      if (existingInFlight) {
        return existingInFlight;
      }

      const cached = this.state.detailQueries[queryKey];
      if (cached && cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prevEntry = this.state.detailQueries[queryKey];

    this.setState({
      detailQueries: {
        ...this.state.detailQueries,
        [queryKey]: {
          data: prevEntry?.data ?? null,
          isLoading: true,
          error: null,
          isStale: prevEntry?.isStale ?? false,
          updatedAt: prevEntry?.updatedAt ?? null,
        },
      },
    });

    const promise = (async (): Promise<Lead | null> => {
      try {
        const lead = await apiGetLead(cleanId, { client: this.client });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [queryKey]: {
              data: lead,
              isLoading: false,
              error: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return lead;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const message = extractLeadApiErrorMessage(err, "Failed to load lead details.");
        const currentEntry = this.state.detailQueries[queryKey];
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [queryKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: message,
              isStale: currentEntry?.isStale ?? false,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        return null;
      } finally {
        this.inFlightDetailFetches.delete(queryKey);
      }
    })();

    this.inFlightDetailFetches.set(queryKey, promise);
    return promise;
  };

  /**
   * Marks cached Lead list/detail queries stale and optionally refreshes the active list.
   */
  invalidateLeadQueries = async (
    options: { leadId?: string; refetchActive?: boolean } = {}
  ): Promise<void> => {
    const { leadId, refetchActive = true } = options;

    const updatedListQueries: Record<string, LeadListCacheEntry> = {};
    for (const [key, entry] of Object.entries(this.state.listQueries)) {
      updatedListQueries[key] = { ...entry, isStale: true };
    }

    const updatedDetailQueries: Record<string, LeadDetailCacheEntry> = {
      ...this.state.detailQueries,
    };
    if (leadId && this.currentBusinessId) {
      const detailKey = buildLeadDetailQueryKey(this.currentBusinessId, leadId);
      if (updatedDetailQueries[detailKey]) {
        updatedDetailQueries[detailKey] = {
          ...updatedDetailQueries[detailKey],
          isStale: true,
        };
      }
    }

    this.setState({
      listQueries: updatedListQueries,
      detailQueries: updatedDetailQueries,
    });

    if (refetchActive && this.currentBusinessId && this.state.activeListQueryKey) {
      await this.fetchLeads(this.state.activeFilters, { force: true });
    }
  };

  /**
   * Updates lead status and synchronizes/invalidates cached list and detail queries.
   */
  updateLeadStatus = async (
    leadId: string,
    payload: LeadStatusUpdate,
    options: { refetchActiveList?: boolean } = {}
  ): Promise<Lead> => {
    const { refetchActiveList = true } = options;
    const cleanId = leadId.trim();
    const requestEpoch = this.tenantEpoch;

    this.setState({
      isMutating: true,
      mutatingLeadId: cleanId,
      mutationError: null,
    });

    try {
      const updated = await apiUpdateLeadStatus(
        cleanId,
        { status: payload.status },
        { client: this.client }
      );

      if (requestEpoch !== this.tenantEpoch) {
        return updated;
      }

      // Immediately patch matching detail and list caches, then mark list queries stale
      const nextListQueries: Record<string, LeadListCacheEntry> = {};
      for (const [key, entry] of Object.entries(this.state.listQueries)) {
        if (!entry.data) {
          nextListQueries[key] = { ...entry, isStale: true };
          continue;
        }
        const patchedItems = entry.data.items.map((item) =>
          item.id === updated.id ? updated : item
        );
        nextListQueries[key] = {
          ...entry,
          data: { ...entry.data, items: patchedItems },
          isStale: true,
        };
      }

      const detailKey = buildLeadDetailQueryKey(this.currentBusinessId, updated.id);
      const nextDetailQueries: Record<string, LeadDetailCacheEntry> = {
        ...this.state.detailQueries,
        [detailKey]: {
          data: updated,
          isLoading: false,
          error: null,
          isStale: false,
          updatedAt: Date.now(),
        },
      };

      this.setState({
        listQueries: nextListQueries,
        detailQueries: nextDetailQueries,
        isMutating: false,
        mutatingLeadId: null,
        mutationError: null,
      });

      if (refetchActiveList && this.currentBusinessId && this.state.activeListQueryKey) {
        await this.fetchLeads(this.state.activeFilters, { force: true });
      }

      return updated;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        this.setState({
          isMutating: false,
          mutatingLeadId: null,
          mutationError: extractLeadApiErrorMessage(
            err,
            "Failed to update lead status."
          ),
        });
      }
      throw err;
    }
  };

  /**
   * Streams tenant leads as a CSV Blob using current or explicit export filters.
   */
  exportLeads = async (
    filters?: LeadExportParameters | LeadFilters
  ): Promise<LeadExportResult> => {
    const requestEpoch = this.tenantEpoch;
    this.setState({
      isExporting: true,
      exportError: null,
    });

    try {
      const effectiveFilters = filters ?? this.state.activeFilters;
      const result = await apiExportLeads(effectiveFilters, { client: this.client });
      if (requestEpoch === this.tenantEpoch) {
        this.setState({
          isExporting: false,
          exportError: null,
        });
      }
      return result;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        this.setState({
          isExporting: false,
          exportError: extractLeadApiErrorMessage(err, "Failed to export leads CSV."),
        });
      }
      throw err;
    }
  };

  clearErrors = (): void => {
    if (this.state.mutationError !== null || this.state.exportError !== null) {
      this.setState({
        mutationError: null,
        exportError: null,
      });
    }
  };

  reset = (): void => {
    this.tenantEpoch += 1;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();
    this.setState({ ...INITIAL_LEAD_STATE });
  };
}
