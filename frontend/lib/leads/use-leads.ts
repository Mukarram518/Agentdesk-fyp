"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
} from "react";
import type {
  Lead,
  LeadExportParameters,
  LeadExportResult,
  LeadFilters,
  LeadListResponse,
  LeadStatusUpdate,
} from "@/types/leads";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  buildLeadDetailQueryKey,
  buildLeadListQueryKey,
  LeadStore,
  normalizeLeadFilters,
  type LeadState,
  type NormalizedLeadFilters,
} from "./lead-store";

export const LeadContext = createContext<LeadStore | null>(null);

const sharedStoresByClient = new WeakMap<ApiClient, Map<string, LeadStore>>();

registerSessionCacheCleaner((client) => {
  const byBiz = sharedStoresByClient.get(client);
  if (!byBiz) return;
  for (const store of byBiz.values()) {
    store.reset();
  }
  byBiz.clear();
  sharedStoresByClient.delete(client);
});

/**
 * Resolves a shared tenant-scoped LeadStore for a given (ApiClient, businessId) pair,
 * ensuring `useLeads`, `useLead`, `useUpdateLeadStatus`, and `useExportLeads`
 * automatically share query caches and invalidation even without a Provider,
 * while strictly isolating tenant stores by businessId.
 */
export function getSharedLeadStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): LeadStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, LeadStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new LeadStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface LeadProviderProps {
  children?: React.ReactNode;
  store?: LeadStore;
  client?: ApiClient;
  businessId?: string | null;
}

/**
 * Optional React context provider scoping LeadStore to a sub-tree or custom store in tests.
 */
export function LeadProvider({
  children,
  store: injectedStore,
  client,
  businessId: explicitBusinessId,
}: LeadProviderProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(
    () =>
      injectedStore ??
      new LeadStore({
        businessId: resolvedBusinessId,
        client,
      }),
    [injectedStore, resolvedBusinessId, client]
  );

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, false);
    }
  }, [store, resolvedBusinessId]);

  return React.createElement(LeadContext.Provider, { value: store }, children);
}

function useResolvedLeadStore(options: {
  businessId?: string | null;
  client?: ApiClient;
  store?: LeadStore;
}): { store: LeadStore; businessId: string | null } {
  const businessContext = useContext(BusinessContext);
  const contextStore = useContext(LeadContext);

  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(() => {
    if (options.store) {
      return options.store;
    }
    if (contextStore) {
      return contextStore;
    }
    return getSharedLeadStore(options.client || apiClient, resolvedBusinessId);
  }, [options.store, options.client, contextStore, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, false);
    }
  }, [store, resolvedBusinessId]);

  return { store, businessId: resolvedBusinessId };
}

export interface UseLeadsOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: LeadStore;
  enabled?: boolean;
}

export interface UseLeadsReturn {
  leads: Lead[];
  items: Lead[];
  data: LeadListResponse | null;
  total: number;
  limit: number;
  offset: number;
  filters: NormalizedLeadFilters;
  queryKey: string;
  isLoading: boolean;
  isStale: boolean;
  isEmpty: boolean;
  error: string | null;
  refetch: () => Promise<LeadListResponse | null>;
  setFilters: (nextFilters?: LeadFilters) => Promise<LeadListResponse | null>;
  store: LeadStore;
}

/**
 * React hook for paginated, filtered, and sorted Lead Inbox queries.
 */
export function useLeads(
  filters?: LeadFilters,
  options: UseLeadsOptions = {}
): UseLeadsReturn {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedLeadStore(options);

  const queryKey = buildLeadListQueryKey(businessId, filters);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const normalizedFilters = useMemo(() => normalizeLeadFilters(filters), [queryKey]);

  const state: LeadState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  useEffect(() => {
    if (!enabled || !businessId) {
      return;
    }
    if (store.getBusinessId() !== businessId) {
      store.setBusinessId(businessId, false);
    }
    void store.fetchLeads(normalizedFilters).catch(() => {});
  }, [enabled, businessId, store, queryKey, normalizedFilters]);

  const entry = state.listQueries[queryKey];
  const data = entry?.data ?? null;
  const items = data?.items ?? [];
  const isLoading = entry?.isLoading ?? false;
  const error = entry?.error ?? null;

  const refetch = useCallback(async () => {
    return store.fetchLeads(normalizedFilters, { force: true });
  }, [store, normalizedFilters]);

  const setFilters = useCallback(
    async (nextFilters?: LeadFilters) => {
      return store.fetchLeads(nextFilters);
    },
    [store]
  );

  return {
    leads: items,
    items,
    data,
    total: data?.total ?? 0,
    limit: data?.limit ?? normalizedFilters.limit,
    offset: data?.offset ?? normalizedFilters.offset,
    filters: normalizedFilters,
    queryKey,
    isLoading,
    isStale: entry?.isStale ?? false,
    isEmpty: !isLoading && error === null && data !== null && items.length === 0,
    error,
    refetch,
    setFilters,
    store,
  };
}

export interface UseLeadOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: LeadStore;
  enabled?: boolean;
}

export interface UseLeadReturn {
  lead: Lead | null;
  queryKey: string;
  isLoading: boolean;
  isStale: boolean;
  error: string | null;
  refetch: () => Promise<Lead | null>;
  store: LeadStore;
}

/**
 * React hook for retrieving a single tenant-scoped Lead by ID.
 */
export function useLead(
  leadId: string | null | undefined,
  options: UseLeadOptions = {}
): UseLeadReturn {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedLeadStore(options);

  const cleanLeadId = leadId?.trim() || "";
  const queryKey = buildLeadDetailQueryKey(businessId, cleanLeadId);

  const state: LeadState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  useEffect(() => {
    if (!enabled || !businessId || !cleanLeadId) {
      return;
    }
    if (store.getBusinessId() !== businessId) {
      store.setBusinessId(businessId, false);
    }
    void store.fetchLead(cleanLeadId).catch(() => {});
  }, [enabled, businessId, cleanLeadId, store, queryKey]);

  const entry = state.detailQueries[queryKey];

  const refetch = useCallback(async () => {
    if (!cleanLeadId) {
      return null;
    }
    return store.fetchLead(cleanLeadId, { force: true });
  }, [store, cleanLeadId]);

  return {
    lead: entry?.data ?? null,
    queryKey,
    isLoading: entry?.isLoading ?? false,
    isStale: entry?.isStale ?? false,
    error: entry?.error ?? null,
    refetch,
    store,
  };
}

export interface UseLeadMutationOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: LeadStore;
}

export interface UseUpdateLeadStatusReturn {
  updateLeadStatus: (
    leadId: string,
    payload: LeadStatusUpdate,
    options?: { refetchActiveList?: boolean }
  ) => Promise<Lead>;
  isUpdating: boolean;
  isMutating: boolean;
  mutatingLeadId: string | null;
  error: string | null;
  clearError: () => void;
  store: LeadStore;
}

/**
 * React hook for updating lead lifecycle status while invalidating/refreshing queries.
 */
export function useUpdateLeadStatus(
  options: UseLeadMutationOptions = {}
): UseUpdateLeadStatusReturn {
  const { store } = useResolvedLeadStore(options);

  const state: LeadState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const updateLeadStatus = useCallback(
    async (
      leadId: string,
      payload: LeadStatusUpdate,
      callOptions?: { refetchActiveList?: boolean }
    ) => {
      return store.updateLeadStatus(leadId, payload, callOptions);
    },
    [store]
  );

  return {
    updateLeadStatus,
    isUpdating: state.isMutating,
    isMutating: state.isMutating,
    mutatingLeadId: state.mutatingLeadId,
    error: state.mutationError,
    clearError: store.clearErrors,
    store,
  };
}

export interface UseLeadExportOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: LeadStore;
}

export interface UseExportLeadsReturn {
  exportLeads: (
    filters?: LeadExportParameters | LeadFilters
  ) => Promise<LeadExportResult>;
  isExporting: boolean;
  error: string | null;
  clearError: () => void;
  store: LeadStore;
}

/**
 * React hook for exporting filtered tenant leads as a CSV Blob.
 */
export function useExportLeads(
  options: UseLeadExportOptions = {}
): UseExportLeadsReturn {
  const { store } = useResolvedLeadStore(options);

  const state: LeadState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const exportLeads = useCallback(
    async (filters?: LeadExportParameters | LeadFilters) => {
      return store.exportLeads(filters);
    },
    [store]
  );

  return {
    exportLeads,
    isExporting: state.isExporting,
    error: state.exportError,
    clearError: store.clearErrors,
    store,
  };
}
