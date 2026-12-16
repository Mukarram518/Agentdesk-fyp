/**
 * AgentDesk Owner Global Search Store (Phase 17 Stage 3).
 *
 * Guarantees:
 * 1. Tenant isolation via `tenantEpoch` and immediate cache wipe on switch/reset.
 * 2. Sequence guards preventing older responses from overwriting newer queries.
 * 3. Safe query normalization matching backend bounds (1..120 chars).
 */

import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import type {
  GlobalSearchResponse,
  GlobalSearchResultItem,
} from "@/types/search";

export const MAX_SEARCH_QUERY_LENGTH = 120;

export interface GlobalSearchSection {
  key: "conversations" | "leads" | "appointments" | "knowledge";
  label: string;
  items: GlobalSearchResultItem[];
}

export interface GlobalSearchStoreState {
  query: string;
  results: GlobalSearchResponse | null;
  isLoading: boolean;
  error: string | null;
  isForbidden: boolean;
  hasSearched: boolean;
}

export const INITIAL_GLOBAL_SEARCH_STATE: GlobalSearchStoreState = Object.freeze({
  query: "",
  results: null,
  isLoading: false,
  error: null,
  isForbidden: false,
  hasSearched: false,
});

export function buildSearchSections(
  response: GlobalSearchResponse | null
): GlobalSearchSection[] {
  if (!response) return [];
  const raw: GlobalSearchSection[] = [
    { key: "conversations", label: "Conversations", items: response.conversations },
    { key: "leads", label: "Leads", items: response.leads },
    { key: "appointments", label: "Appointments", items: response.appointments },
    { key: "knowledge", label: "Knowledge Base", items: response.knowledge },
  ];
  return raw.filter((section) => section.items.length > 0);
}

export function flattenSearchResults(
  response: GlobalSearchResponse | null
): GlobalSearchResultItem[] {
  return buildSearchSections(response).flatMap((section) => section.items);
}

export function normalizeFrontendSearchQuery(raw: string): string {
  return raw.replace(/\s+/g, " ").trim().slice(0, MAX_SEARCH_QUERY_LENGTH);
}

export interface GlobalSearchStoreOptions {
  businessId?: string | null;
  client?: ApiClient;
  defaultLimit?: number;
}

export class GlobalSearchStore {
  private state: GlobalSearchStoreState = INITIAL_GLOBAL_SEARCH_STATE;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private requestSeq = 0;
  private client: ApiClient;
  private defaultLimit: number;

  constructor(options: GlobalSearchStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.currentBusinessId =
      options.businessId && options.businessId.trim()
        ? options.businessId.trim()
        : null;
    this.defaultLimit = options.defaultLimit ?? 5;
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): GlobalSearchStoreState => this.state;

  getServerSnapshot = (): GlobalSearchStoreState => INITIAL_GLOBAL_SEARCH_STATE;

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

  private patchState(patch: Partial<GlobalSearchStoreState>): void {
    this.state = {
      ...this.state,
      ...patch,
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
    this.requestSeq += 1;
    this.currentBusinessId = normalized;
    this.state = INITIAL_GLOBAL_SEARCH_STATE;
    if (shouldEmit) {
      this.emit();
    }
  }

  reset(): void {
    this.tenantEpoch += 1;
    this.requestSeq += 1;
    this.currentBusinessId = null;
    this.state = INITIAL_GLOBAL_SEARCH_STATE;
    this.emit();
  }

  clearSearch(): void {
    this.requestSeq += 1;
    this.state = INITIAL_GLOBAL_SEARCH_STATE;
    this.emit();
  }

  async search(
    rawQuery: string,
    options: { limit?: number } = {}
  ): Promise<GlobalSearchResponse | null> {
    const targetBusinessId = this.currentBusinessId;
    if (!targetBusinessId) {
      return null;
    }

    const cleanQuery = normalizeFrontendSearchQuery(rawQuery);
    if (!cleanQuery) {
      this.requestSeq += 1;
      this.patchState({
        query: rawQuery,
        results: null,
        isLoading: false,
        error: null,
        hasSearched: false,
      });
      return null;
    }

    const epoch = this.tenantEpoch;
    this.requestSeq += 1;
    const seq = this.requestSeq;

    this.patchState({
      query: rawQuery,
      isLoading: true,
      error: null,
      isForbidden: false,
    });

    try {
      const response = await this.client.globalSearch({
        q: cleanQuery,
        limit: options.limit ?? this.defaultLimit,
      });
      if (
        this.tenantEpoch !== epoch ||
        this.requestSeq !== seq ||
        this.currentBusinessId !== targetBusinessId
      ) {
        return null;
      }

      this.patchState({
        results: response,
        isLoading: false,
        error: null,
        isForbidden: false,
        hasSearched: true,
      });
      return response;
    } catch (err: unknown) {
      if (
        this.tenantEpoch !== epoch ||
        this.requestSeq !== seq ||
        this.currentBusinessId !== targetBusinessId
      ) {
        return null;
      }
      const forbidden = err instanceof ApiHttpError && err.status === 403;
      const message = forbidden
        ? "Only business owners can search workspace records."
        : isApiClientError(err)
        ? err.message || "Unable to complete search right now."
        : "Unable to complete search right now.";
      this.patchState({
        isLoading: false,
        error: message,
        isForbidden: forbidden,
        hasSearched: true,
      });
      return null;
    }
  }
}
