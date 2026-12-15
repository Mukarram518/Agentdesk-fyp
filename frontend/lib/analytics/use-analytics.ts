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
  AnalyticsBundle,
  AnalyticsDateRangeParams,
} from "@/types/analytics";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  AnalyticsStore,
  buildAnalyticsQueryKey,
  type AnalyticsState,
} from "./analytics-store";

export const AnalyticsContext = createContext<AnalyticsStore | null>(null);

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, AnalyticsStore>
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

export function getSharedAnalyticsStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): AnalyticsStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, AnalyticsStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new AnalyticsStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface AnalyticsProviderProps {
  children?: React.ReactNode;
  store?: AnalyticsStore;
  client?: ApiClient;
  businessId?: string | null;
}

export function AnalyticsProvider({
  children,
  store: injectedStore,
  client,
  businessId: explicitBusinessId,
}: AnalyticsProviderProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(
    () =>
      injectedStore ??
      new AnalyticsStore({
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
    AnalyticsContext.Provider,
    { value: store },
    children
  );
}

export interface UseAnalyticsOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: AnalyticsStore;
  enabled?: boolean;
}

export interface UseAnalyticsResult {
  data: AnalyticsBundle | null;
  isLoading: boolean;
  error: string | null;
  isForbidden: boolean;
  refetch: () => Promise<void>;
}

export function useAnalytics(
  params?: AnalyticsDateRangeParams,
  options: UseAnalyticsOptions = {}
): UseAnalyticsResult {
  const { enabled = true } = options;
  const businessContext = useContext(BusinessContext);
  const contextStore = useContext(AnalyticsContext);

  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(() => {
    if (options.store) return options.store;
    if (contextStore) return contextStore;
    return getSharedAnalyticsStore(
      options.client || apiClient,
      resolvedBusinessId
    );
  }, [options.store, options.client, contextStore, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, true);
    }
  }, [store, resolvedBusinessId]);

  const normalizedParams = useMemo<AnalyticsDateRangeParams>(
    () => ({
      date_from: params?.date_from ?? null,
      date_to: params?.date_to ?? null,
    }),
    [params?.date_from, params?.date_to]
  );

  const queryKey = useMemo(
    () => buildAnalyticsQueryKey(resolvedBusinessId, normalizedParams),
    [resolvedBusinessId, normalizedParams]
  );

  const state: AnalyticsState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const entry = state.queries[queryKey];

  useEffect(() => {
    if (!enabled || !resolvedBusinessId) return;
    void store.fetchAnalytics(normalizedParams);
  }, [enabled, resolvedBusinessId, queryKey, store, normalizedParams]);

  const refetch = useCallback(async () => {
    if (!resolvedBusinessId) return;
    await store.fetchAnalytics(normalizedParams, { force: true });
  }, [resolvedBusinessId, store, normalizedParams]);

  return {
    data: entry?.data ?? null,
    isLoading: entry?.isLoading ?? false,
    error: entry?.error ?? null,
    isForbidden: entry?.isForbidden ?? false,
    refetch,
  };
}
