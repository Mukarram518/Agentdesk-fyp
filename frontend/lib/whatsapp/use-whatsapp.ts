"use client";

import { useContext, useEffect, useMemo, useSyncExternalStore } from "react";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import type { WhatsAppConnectDraft } from "@/types/whatsapp";
import {
  WhatsAppStore,
  type WhatsAppIntegrationState,
} from "./whatsapp-store";

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, WhatsAppStore>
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

export function getSharedWhatsAppStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): WhatsAppStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, WhatsAppStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new WhatsAppStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface UseWhatsAppOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: WhatsAppStore;
  enabled?: boolean;
}

export interface UseWhatsAppReturn {
  state: WhatsAppIntegrationState;
  store: WhatsAppStore;
  refetchStatus: () => Promise<unknown>;
  connect: (draft: WhatsAppConnectDraft) => Promise<unknown>;
  disconnect: () => Promise<unknown>;
  clearFeedback: () => void;
}

export function useWhatsApp(
  options: UseWhatsAppOptions = {}
): UseWhatsAppReturn {
  const { enabled = true } = options;
  const businessContext = useContext(BusinessContext);

  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(() => {
    if (options.store) {
      return options.store;
    }
    return getSharedWhatsAppStore(
      options.client || apiClient,
      resolvedBusinessId
    );
  }, [options.store, options.client, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId);
    }
  }, [store, resolvedBusinessId]);

  const state = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot
  );

  useEffect(() => {
    if (!enabled || !resolvedBusinessId) {
      return;
    }
    void store.fetchStatus();
  }, [enabled, resolvedBusinessId, store]);

  return {
    state,
    store,
    refetchStatus: store.fetchStatus,
    connect: store.connect,
    disconnect: store.disconnect,
    clearFeedback: store.clearFeedback,
  };
}
