"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useSyncExternalStore,
} from "react";
import type { DashboardSummaryResponse } from "@/types/dashboard";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import { DashboardStore, type DashboardState } from "./dashboard-store";

export const DashboardContext = createContext<DashboardStore | null>(null);

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, DashboardStore>
>();

registerSessionCacheCleaner((client) => {
  const byBiz = sharedStoresByClient.get(client);
  if (!byBiz) return;
  for (const store of byBiz.values()) {
    store.reset();
  }
  byBiz.clear();
  sharedStoresByClient.delete(client);
});

export function getSharedDashboardStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): DashboardStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, DashboardStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new DashboardStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface DashboardProviderProps {
  children?: React.ReactNode;
  store?: DashboardStore;
  client?: ApiClient;
  businessId?: string | null;
}

export function DashboardProvider({
  children,
  store: injectedStore,
  client,
  businessId: explicitBusinessId,
}: DashboardProviderProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(
    () =>
      injectedStore ??
      new DashboardStore({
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

  return React.createElement(
    DashboardContext.Provider,
    { value: store },
    children
  );
}

export interface UseDashboardOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: DashboardStore;
  enabled?: boolean;
}

export interface UseDashboardResult {
  summary: DashboardSummaryResponse | null;
  isLoading: boolean;
  error: string | null;
  isForbidden: boolean;
  refetch: () => Promise<void>;
}

export function useDashboard(
  options: UseDashboardOptions = {}
): UseDashboardResult {
  const { enabled = true } = options;
  const businessContext = useContext(BusinessContext);
  const contextStore = useContext(DashboardContext);

  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(() => {
    if (options.store) return options.store;
    if (contextStore) return contextStore;
    return getSharedDashboardStore(
      options.client || apiClient,
      resolvedBusinessId
    );
  }, [options.store, options.client, contextStore, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, true);
    }
  }, [store, resolvedBusinessId]);

  const state: DashboardState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  useEffect(() => {
    if (!enabled || !resolvedBusinessId) return;
    void store.fetchSummary();
  }, [enabled, resolvedBusinessId, store]);

  const refetch = useCallback(async () => {
    if (!resolvedBusinessId) return;
    await store.fetchSummary({ force: true });
  }, [resolvedBusinessId, store]);

  return {
    summary: state.summary,
    isLoading: state.isLoading,
    error: state.error,
    isForbidden: state.isForbidden,
    refetch,
  };
}
