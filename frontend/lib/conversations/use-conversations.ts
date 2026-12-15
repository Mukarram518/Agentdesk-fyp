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
  ConversationDetail,
  ConversationFilters,
  ConversationSummary,
} from "@/types/conversations";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  buildConversationDetailQueryKey,
  buildConversationListQueryKey,
  ConversationStore,
  normalizeConversationFilters,
  type ConversationState,
  type NormalizedConversationFilters,
} from "./conversation-store";

export const ConversationContext = createContext<ConversationStore | null>(null);

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, ConversationStore>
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

export function getSharedConversationStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): ConversationStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, ConversationStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new ConversationStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface ConversationProviderProps {
  children?: React.ReactNode;
  store?: ConversationStore;
  client?: ApiClient;
  businessId?: string | null;
}

export function ConversationProvider({
  children,
  store: injectedStore,
  client,
  businessId: explicitBusinessId,
}: ConversationProviderProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(
    () =>
      injectedStore ??
      new ConversationStore({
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
    ConversationContext.Provider,
    { value: store },
    children
  );
}

function useResolvedConversationStore(options: {
  businessId?: string | null;
  client?: ApiClient;
  store?: ConversationStore;
}): { store: ConversationStore; businessId: string | null } {
  const businessContext = useContext(BusinessContext);
  const contextStore = useContext(ConversationContext);

  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(() => {
    if (options.store) return options.store;
    if (contextStore) return contextStore;
    return getSharedConversationStore(
      options.client || apiClient,
      resolvedBusinessId
    );
  }, [options.store, options.client, contextStore, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, true);
    }
  }, [store, resolvedBusinessId]);

  return { store, businessId: resolvedBusinessId };
}

export interface UseConversationsOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: ConversationStore;
  enabled?: boolean;
}

export interface UseConversationsResult {
  conversations: ConversationSummary[];
  total: number;
  limit: number;
  offset: number;
  isLoading: boolean;
  error: string | null;
  isStale: boolean;
  filters: NormalizedConversationFilters;
  refetch: () => Promise<void>;
}

export function useConversations(
  filters?: ConversationFilters,
  options: UseConversationsOptions = {}
): UseConversationsResult {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedConversationStore(options);

  const normalizedFilters = useMemo(
    () => normalizeConversationFilters(filters),
    [filters]
  );
  const queryKey = useMemo(
    () => buildConversationListQueryKey(businessId, normalizedFilters),
    [businessId, normalizedFilters]
  );

  const state: ConversationState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const entry = state.listQueries[queryKey];

  useEffect(() => {
    if (!enabled || !businessId) return;
    void store.fetchConversations(normalizedFilters);
  }, [enabled, businessId, queryKey, store, normalizedFilters]);

  const refetch = useCallback(async () => {
    if (!businessId) return;
    await store.fetchConversations(normalizedFilters, { force: true });
  }, [businessId, store, normalizedFilters]);

  return {
    conversations: entry?.data?.items ?? [],
    total: entry?.data?.total ?? 0,
    limit: entry?.data?.limit ?? normalizedFilters.limit,
    offset: entry?.data?.offset ?? normalizedFilters.offset,
    isLoading: entry?.isLoading ?? false,
    error: entry?.error ?? null,
    isStale: entry?.isStale ?? false,
    filters: normalizedFilters,
    refetch,
  };
}

export interface UseConversationDetailOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: ConversationStore;
  enabled?: boolean;
}

export interface UseConversationDetailResult {
  conversation: ConversationDetail | null;
  isLoading: boolean;
  error: string | null;
  refetch: () => Promise<void>;
}

export function useConversationDetail(
  conversationId: string | null | undefined,
  options: UseConversationDetailOptions = {}
): UseConversationDetailResult {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedConversationStore(options);

  const detailKey = useMemo(
    () => buildConversationDetailQueryKey(businessId, conversationId),
    [businessId, conversationId]
  );

  const state: ConversationState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const entry = state.detailQueries[detailKey];

  useEffect(() => {
    if (!enabled || !businessId || !conversationId) return;
    void store.fetchConversationDetail(conversationId);
  }, [enabled, businessId, conversationId, store]);

  const refetch = useCallback(async () => {
    if (!businessId || !conversationId) return;
    await store.fetchConversationDetail(conversationId, { force: true });
  }, [businessId, conversationId, store]);

  return {
    conversation: entry?.data ?? null,
    isLoading: entry?.isLoading ?? false,
    error: entry?.error ?? null,
    refetch,
  };
}
