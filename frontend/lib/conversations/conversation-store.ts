/**
 * AgentDesk Conversation History State Store (Phase 13).
 *
 * Guarantees:
 * 1. Business-tenant isolation (wipes caches and increments tenantEpoch on switch/logout).
 * 2. Deterministic query keys incorporating filters, allowlisted sort, and pagination.
 * 3. In-flight request deduplication and stale-response rejection via tenantEpoch checks.
 * 4. SSR-safe immutable snapshots for React 19 `useSyncExternalStore`.
 */

import type {
  ConversationChannel,
  ConversationDetail,
  ConversationFilters,
  ConversationLanguage,
  ConversationListResponse,
  ConversationSortField,
  ConversationSortOrder,
  ConversationStatus,
} from "@/types/conversations";
import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import {
  getConversation as apiGetConversation,
  listConversations as apiListConversations,
} from "@/lib/api/conversations";

export interface NormalizedConversationFilters {
  channel: ConversationChannel | null;
  language: ConversationLanguage | null;
  status: ConversationStatus | null;
  q: string | null;
  date_from: string | null;
  date_to: string | null;
  sort: ConversationSortField;
  order: ConversationSortOrder;
  limit: number;
  offset: number;
}

export const DEFAULT_CONVERSATION_FILTERS: Readonly<NormalizedConversationFilters> =
  Object.freeze({
    channel: null,
    language: null,
    status: null,
    q: null,
    date_from: null,
    date_to: null,
    sort: "started_at",
    order: "desc",
    limit: 20,
    offset: 0,
  });

export interface ConversationListCacheEntry {
  data: ConversationListResponse | null;
  isLoading: boolean;
  error: string | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface ConversationDetailCacheEntry {
  data: ConversationDetail | null;
  isLoading: boolean;
  error: string | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface ConversationState {
  listQueries: Record<string, ConversationListCacheEntry>;
  detailQueries: Record<string, ConversationDetailCacheEntry>;
  activeListQueryKey: string | null;
  activeFilters: NormalizedConversationFilters;
}

export const INITIAL_CONVERSATION_STATE: ConversationState = Object.freeze({
  listQueries: Object.freeze({}),
  detailQueries: Object.freeze({}),
  activeListQueryKey: null,
  activeFilters: DEFAULT_CONVERSATION_FILTERS,
});

export function normalizeConversationFilters(
  filters?: ConversationFilters
): NormalizedConversationFilters {
  const cleanQ =
    filters?.q && typeof filters.q === "string" ? filters.q.trim() || null : null;
  return {
    channel: filters?.channel ?? null,
    language: filters?.language ?? null,
    status: filters?.status ?? null,
    q: cleanQ,
    date_from: filters?.date_from ?? null,
    date_to: filters?.date_to ?? null,
    sort: filters?.sort ?? "started_at",
    order: filters?.order ?? "desc",
    limit: filters?.limit ?? 20,
    offset: filters?.offset ?? 0,
  };
}

export function toApiConversationFilters(
  filters: NormalizedConversationFilters
): ConversationFilters {
  const result: ConversationFilters = {
    sort: filters.sort,
    order: filters.order,
    limit: filters.limit,
    offset: filters.offset,
  };
  if (filters.channel) result.channel = filters.channel;
  if (filters.language) result.language = filters.language;
  if (filters.status) result.status = filters.status;
  if (filters.q) result.q = filters.q;
  if (filters.date_from) result.date_from = filters.date_from;
  if (filters.date_to) result.date_to = filters.date_to;
  return result;
}

export function buildConversationListQueryKey(
  businessId: string | null | undefined,
  filters?: ConversationFilters
): string {
  const normalized = normalizeConversationFilters(filters);
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  return `conversations:${scopedBiz}:list:${JSON.stringify([
    normalized.channel,
    normalized.language,
    normalized.status,
    normalized.q,
    normalized.date_from,
    normalized.date_to,
    normalized.sort,
    normalized.order,
    normalized.limit,
    normalized.offset,
  ])}`;
}

export function buildConversationDetailQueryKey(
  businessId: string | null | undefined,
  conversationId: string | null | undefined
): string {
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  const scopedId =
    conversationId && conversationId.trim() ? conversationId.trim() : "none";
  return `conversations:${scopedBiz}:detail:${scopedId}`;
}

export function extractConversationApiErrorMessage(
  error: unknown,
  fallback = "Unable to load conversation history."
): string {
  if (error instanceof ApiHttpError) {
    if (error.status === 404) {
      return "Conversation not found or no longer accessible.";
    }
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
    return error.message || fallback;
  }
  return fallback;
}

export interface ConversationStoreOptions {
  client?: ApiClient;
  businessId?: string | null;
}

export class ConversationStore {
  private state: ConversationState;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private inFlightListFetches = new Map<
    string,
    Promise<ConversationListResponse | null>
  >();
  private inFlightDetailFetches = new Map<
    string,
    Promise<ConversationDetail | null>
  >();

  constructor(options: ConversationStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.currentBusinessId = options.businessId ?? null;
    this.state = INITIAL_CONVERSATION_STATE;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): ConversationState => this.state;

  getServerSnapshot = (): ConversationState => INITIAL_CONVERSATION_STATE;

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

  private setState(partial: Partial<ConversationState>): void {
    this.state = {
      ...this.state,
      ...partial,
    };
    this.emit();
  }

  setBusinessId(businessId: string | null, shouldEmit = true): void {
    const normalized = businessId && businessId.trim() ? businessId.trim() : null;
    if (this.currentBusinessId === normalized) {
      return;
    }
    this.tenantEpoch += 1;
    this.currentBusinessId = normalized;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();
    this.state = {
      ...INITIAL_CONVERSATION_STATE,
    };
    if (shouldEmit) {
      this.emit();
    }
  }

  reset(): void {
    this.tenantEpoch += 1;
    this.currentBusinessId = null;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();
    this.state = INITIAL_CONVERSATION_STATE;
    this.emit();
  }

  async fetchConversations(
    filters?: ConversationFilters,
    options: { force?: boolean } = {}
  ): Promise<ConversationListResponse | null> {
    if (!this.currentBusinessId) {
      return null;
    }

    const normalized = normalizeConversationFilters(filters);
    const queryKey = buildConversationListQueryKey(
      this.currentBusinessId,
      normalized
    );
    const existing = this.state.listQueries[queryKey];

    if (
      !options.force &&
      existing &&
      existing.data !== null &&
      !existing.isStale &&
      !existing.isLoading
    ) {
      if (this.state.activeListQueryKey !== queryKey) {
        this.setState({
          activeListQueryKey: queryKey,
          activeFilters: normalized,
        });
      }
      return existing.data;
    }

    const activeInFlight = this.inFlightListFetches.get(queryKey);
    if (activeInFlight) {
      return activeInFlight;
    }

    const requestEpoch = this.tenantEpoch;
    const requestBusinessId = this.currentBusinessId;

    this.setState({
      activeListQueryKey: queryKey,
      activeFilters: normalized,
      listQueries: {
        ...this.state.listQueries,
        [queryKey]: {
          data: existing?.data ?? null,
          isLoading: true,
          error: null,
          isStale: existing?.isStale ?? false,
          updatedAt: existing?.updatedAt ?? null,
        },
      },
    });

    const fetchPromise = apiListConversations(toApiConversationFilters(normalized), {
      client: this.client,
    })
      .then((response) => {
        if (
          this.tenantEpoch !== requestEpoch ||
          this.currentBusinessId !== requestBusinessId
        ) {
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
      })
      .catch((err) => {
        if (
          this.tenantEpoch !== requestEpoch ||
          this.currentBusinessId !== requestBusinessId
        ) {
          return null;
        }
        const safeMessage = extractConversationApiErrorMessage(err);
        const currentEntry = this.state.listQueries[queryKey];
        this.setState({
          listQueries: {
            ...this.state.listQueries,
            [queryKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: safeMessage,
              isStale: true,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        return null;
      })
      .finally(() => {
        if (this.inFlightListFetches.get(queryKey) === fetchPromise) {
          this.inFlightListFetches.delete(queryKey);
        }
      });

    this.inFlightListFetches.set(queryKey, fetchPromise);
    return fetchPromise;
  }

  async fetchConversationDetail(
    conversationId: string,
    options: { force?: boolean } = {}
  ): Promise<ConversationDetail | null> {
    if (!this.currentBusinessId) {
      return null;
    }
    const cleanId = conversationId.trim();
    if (!cleanId) {
      return null;
    }

    const detailKey = buildConversationDetailQueryKey(
      this.currentBusinessId,
      cleanId
    );
    const existing = this.state.detailQueries[detailKey];

    if (
      !options.force &&
      existing &&
      existing.data !== null &&
      !existing.isStale &&
      !existing.isLoading
    ) {
      return existing.data;
    }

    const activeInFlight = this.inFlightDetailFetches.get(detailKey);
    if (activeInFlight) {
      return activeInFlight;
    }

    const requestEpoch = this.tenantEpoch;
    const requestBusinessId = this.currentBusinessId;

    this.setState({
      detailQueries: {
        ...this.state.detailQueries,
        [detailKey]: {
          data: existing?.data ?? null,
          isLoading: true,
          error: null,
          isStale: existing?.isStale ?? false,
          updatedAt: existing?.updatedAt ?? null,
        },
      },
    });

    const fetchPromise = apiGetConversation(cleanId, { client: this.client })
      .then((detail) => {
        if (
          this.tenantEpoch !== requestEpoch ||
          this.currentBusinessId !== requestBusinessId
        ) {
          return null;
        }
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [detailKey]: {
              data: detail,
              isLoading: false,
              error: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return detail;
      })
      .catch((err) => {
        if (
          this.tenantEpoch !== requestEpoch ||
          this.currentBusinessId !== requestBusinessId
        ) {
          return null;
        }
        const safeMessage = extractConversationApiErrorMessage(
          err,
          "Unable to load conversation transcript."
        );
        const currentEntry = this.state.detailQueries[detailKey];
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [detailKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: safeMessage,
              isStale: true,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        return null;
      })
      .finally(() => {
        if (this.inFlightDetailFetches.get(detailKey) === fetchPromise) {
          this.inFlightDetailFetches.delete(detailKey);
        }
      });

    this.inFlightDetailFetches.set(detailKey, fetchPromise);
    return fetchPromise;
  }
}
