"use client";

import { useContext, useEffect, useMemo, useSyncExternalStore } from "react";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  GoogleCalendarStore,
  type GoogleCalendarState,
} from "./google-calendar-store";

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, GoogleCalendarStore>
>();

export function getSharedGoogleCalendarStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): GoogleCalendarStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, GoogleCalendarStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new GoogleCalendarStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface UseGoogleCalendarOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: GoogleCalendarStore;
  enabled?: boolean;
}

export interface UseGoogleCalendarReturn {
  state: GoogleCalendarState;
  store: GoogleCalendarStore;
  refetchStatus: (options?: { loadCalendarsIfConnected?: boolean }) => Promise<unknown>;
  loadCalendars: () => Promise<unknown>;
  startConnect: (redirectFn?: (url: string) => void) => Promise<string | null>;
  selectCalendar: (calendarId: string) => Promise<unknown>;
  disconnect: () => Promise<unknown>;
  clearFeedback: () => void;
}

export function useGoogleCalendar(
  options: UseGoogleCalendarOptions = {}
): UseGoogleCalendarReturn {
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
    return getSharedGoogleCalendarStore(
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
    void store.fetchStatus({ loadCalendarsIfConnected: true });
  }, [enabled, resolvedBusinessId, store]);

  return {
    state,
    store,
    refetchStatus: store.fetchStatus,
    loadCalendars: store.fetchCalendars,
    startConnect: store.startConnect,
    selectCalendar: store.selectCalendar,
    disconnect: store.disconnect,
    clearFeedback: store.clearFeedback,
  };
}
