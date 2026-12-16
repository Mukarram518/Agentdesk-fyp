"use client";

import { useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from "react";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  GlobalSearchStore,
  type GlobalSearchStoreState,
} from "./search-store";

const sharedSearchStoresByClient = new WeakMap<
  ApiClient,
  Map<string, GlobalSearchStore>
>();

registerSessionCacheCleaner((client) => {
  const byBiz = sharedSearchStoresByClient.get(client);
  if (!byBiz) return;
  for (const store of byBiz.values()) {
    store.reset();
  }
  byBiz.clear();
  sharedSearchStoresByClient.delete(client);
});

export function getSharedGlobalSearchStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): GlobalSearchStore {
  let byBiz = sharedSearchStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, GlobalSearchStore>();
    sharedSearchStoresByClient.set(client, byBiz);
  }
  const key = businessId ?? "__none__";
  let store = byBiz.get(key);
  if (!store) {
    store = new GlobalSearchStore({ client, businessId });
    byBiz.set(key, store);
  }
  return store;
}

export interface UseGlobalSearchOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: GlobalSearchStore;
}

export function useGlobalSearch(options: UseGlobalSearchOptions = {}) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);
  const client = options.client || apiClient;

  const store = useMemo(
    () =>
      options.store ??
      getSharedGlobalSearchStore(client, resolvedBusinessId),
    [options.store, client, resolvedBusinessId]
  );

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId);
    }
  }, [store, resolvedBusinessId]);

  const state: GlobalSearchStoreState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const runSearch = useCallback(
    (query: string, limit?: number) => store.search(query, { limit }),
    [store]
  );
  const clearSearch = useCallback(() => store.clearSearch(), [store]);

  return {
    ...state,
    businessId: resolvedBusinessId,
    runSearch,
    clearSearch,
  };
}
