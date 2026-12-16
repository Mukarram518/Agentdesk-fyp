"use client";

import { useCallback, useContext, useEffect, useMemo, useSyncExternalStore } from "react";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import type { ListNotificationsParams } from "@/types/notifications";
import {
  NotificationStore,
  type NotificationStoreState,
} from "./notification-store";

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, NotificationStore>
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

export function getSharedNotificationStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): NotificationStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, NotificationStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const key = businessId ?? "__none__";
  let store = byBiz.get(key);
  if (!store) {
    store = new NotificationStore({ client, businessId });
    byBiz.set(key, store);
  }
  return store;
}

export interface UseNotificationsOptions {
  businessId?: string | null;
  client?: ApiClient;
  autoPollUnread?: boolean;
  pollIntervalMs?: number;
  store?: NotificationStore;
}

export function useNotifications(options: UseNotificationsOptions = {}) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    options.businessId !== undefined
      ? options.businessId
      : (businessContext?.currentBusiness?.id ?? null);
  const client = options.client || apiClient;
  const store = useMemo(
    () =>
      options.store ??
      getSharedNotificationStore(client, resolvedBusinessId),
    [options.store, client, resolvedBusinessId]
  );

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId);
    }
  }, [store, resolvedBusinessId]);

  const state: NotificationStoreState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const fetchUnreadCount = useCallback(() => store.fetchUnreadCount(), [store]);
  const fetchNotifications = useCallback(
    (params?: Omit<ListNotificationsParams, "event_type"> & { unreadOnly?: boolean; append?: boolean }) =>
      store.fetchNotifications({
        unreadOnly: params?.unreadOnly ?? params?.unread_only,
        limit: params?.limit,
        offset: params?.offset,
        append: params?.append,
      }),
    [store]
  );
  const markRead = useCallback(
    (notificationId: string) => store.markRead(notificationId),
    [store]
  );
  const markAllRead = useCallback(() => store.markAllRead(), [store]);

  useEffect(() => {
    if (!options.autoPollUnread || !resolvedBusinessId) {
      return;
    }
    void store.fetchUnreadCount();
    const intervalMs = Math.max(15_000, options.pollIntervalMs ?? 30_000);
    const timer = setInterval(() => {
      void store.fetchUnreadCount();
    }, intervalMs);
    return () => {
      clearInterval(timer);
    };
  }, [options.autoPollUnread, options.pollIntervalMs, resolvedBusinessId, store]);

  return {
    ...state,
    businessId: resolvedBusinessId,
    fetchUnreadCount,
    fetchNotifications,
    markRead,
    markAllRead,
  };
}
