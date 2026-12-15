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
  Appointment,
  AppointmentAvailabilityResponse,
  AppointmentCreatePayload,
  AppointmentFilters,
  AppointmentListResponse,
  AppointmentUpdatePayload,
  BusinessBookingSettings,
  BusinessBookingSettingsUpdatePayload,
} from "@/types/appointments";
import { apiClient, type ApiClient } from "@/lib/api/client";
import { registerSessionCacheCleaner } from "@/lib/auth/session-cleanup";
import { BusinessContext } from "@/lib/business/BusinessContext";
import {
  AppointmentStore,
  buildAppointmentDetailQueryKey,
  buildAppointmentListQueryKey,
  buildAvailabilityQueryKey,
  normalizeAppointmentFilters,
  type AppointmentState,
  type NormalizedAppointmentFilters,
} from "./appointment-store";

export const AppointmentContext = createContext<AppointmentStore | null>(null);

const sharedStoresByClient = new WeakMap<
  ApiClient,
  Map<string, AppointmentStore>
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

export function getSharedAppointmentStore(
  client: ApiClient = apiClient,
  businessId: string | null = null
): AppointmentStore {
  let byBiz = sharedStoresByClient.get(client);
  if (!byBiz) {
    byBiz = new Map<string, AppointmentStore>();
    sharedStoresByClient.set(client, byBiz);
  }
  const cacheKey = businessId ?? "__none__";
  let existing = byBiz.get(cacheKey);
  if (!existing) {
    existing = new AppointmentStore({ client, businessId });
    byBiz.set(cacheKey, existing);
  }
  return existing;
}

export interface AppointmentProviderProps {
  children?: React.ReactNode;
  store?: AppointmentStore;
  client?: ApiClient;
  businessId?: string | null;
}

export function AppointmentProvider({
  children,
  store: injectedStore,
  client,
  businessId: explicitBusinessId,
}: AppointmentProviderProps) {
  const businessContext = useContext(BusinessContext);
  const resolvedBusinessId =
    explicitBusinessId !== undefined
      ? explicitBusinessId
      : (businessContext?.currentBusiness?.id ?? null);

  const store = useMemo(
    () =>
      injectedStore ??
      new AppointmentStore({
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
    AppointmentContext.Provider,
    { value: store },
    children
  );
}

function useResolvedAppointmentStore(options: {
  businessId?: string | null;
  client?: ApiClient;
  store?: AppointmentStore;
}): { store: AppointmentStore; businessId: string | null } {
  const businessContext = useContext(BusinessContext);
  const contextStore = useContext(AppointmentContext);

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
    return getSharedAppointmentStore(
      options.client || apiClient,
      resolvedBusinessId
    );
  }, [options.store, options.client, contextStore, resolvedBusinessId]);

  useEffect(() => {
    if (store.getBusinessId() !== resolvedBusinessId) {
      store.setBusinessId(resolvedBusinessId, false);
    }
  }, [store, resolvedBusinessId]);

  return { store, businessId: resolvedBusinessId };
}

export interface UseAppointmentsOptions {
  businessId?: string | null;
  client?: ApiClient;
  store?: AppointmentStore;
  enabled?: boolean;
}

export interface UseAppointmentsReturn {
  appointments: Appointment[];
  items: Appointment[];
  data: AppointmentListResponse | null;
  total: number;
  limit: number;
  offset: number;
  filters: NormalizedAppointmentFilters;
  queryKey: string;
  isLoading: boolean;
  isStale: boolean;
  isEmpty: boolean;
  error: string | null;
  errorStatus: number | null;
  refetch: () => Promise<AppointmentListResponse | null>;
  setFilters: (
    nextFilters?: AppointmentFilters
  ) => Promise<AppointmentListResponse | null>;
  store: AppointmentStore;
}

export function useAppointments(
  filters?: AppointmentFilters,
  options: UseAppointmentsOptions = {}
): UseAppointmentsReturn {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedAppointmentStore(options);

  const queryKey = buildAppointmentListQueryKey(businessId, filters);
  const statusFilter = filters?.status ?? null;
  const dateFromFilter = filters?.date_from ?? null;
  const dateToFilter = filters?.date_to ?? null;
  const sortFilter = filters?.sort ?? "scheduled_at";
  const orderFilter = filters?.order ?? "asc";
  const limitFilter = filters?.limit ?? 50;
  const offsetFilter = filters?.offset ?? 0;

  const normalizedFilters = useMemo(
    () =>
      normalizeAppointmentFilters({
        status: statusFilter,
        date_from: dateFromFilter,
        date_to: dateToFilter,
        sort: sortFilter,
        order: orderFilter,
        limit: limitFilter,
        offset: offsetFilter,
      }),
    [
      statusFilter,
      dateFromFilter,
      dateToFilter,
      sortFilter,
      orderFilter,
      limitFilter,
      offsetFilter,
    ]
  );

  const state: AppointmentState = useSyncExternalStore(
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
    void store.fetchAppointments(normalizedFilters).catch(() => {});
  }, [enabled, businessId, store, queryKey, normalizedFilters]);

  const entry = state.listQueries[queryKey];
  const data = entry?.data ?? null;
  const items = data?.items ?? [];
  const isLoading = entry?.isLoading ?? false;
  const error = entry?.error ?? null;

  const refetch = useCallback(async () => {
    return store.fetchAppointments(normalizedFilters, { force: true });
  }, [store, normalizedFilters]);

  const setFilters = useCallback(
    async (nextFilters?: AppointmentFilters) => {
      return store.fetchAppointments(nextFilters);
    },
    [store]
  );

  return {
    appointments: items,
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
    errorStatus: entry?.errorStatus ?? null,
    refetch,
    setFilters,
    store,
  };
}

export function useAppointment(
  appointmentId: string | null | undefined,
  options: UseAppointmentsOptions = {}
) {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedAppointmentStore(options);

  const cleanId = appointmentId?.trim() || "";
  const queryKey = buildAppointmentDetailQueryKey(businessId, cleanId);

  const state: AppointmentState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  useEffect(() => {
    if (!enabled || !businessId || !cleanId) {
      return;
    }
    if (store.getBusinessId() !== businessId) {
      store.setBusinessId(businessId, false);
    }
    void store.fetchAppointmentById(cleanId).catch(() => {});
  }, [enabled, businessId, cleanId, store, queryKey]);

  const entry = state.detailQueries[queryKey];

  const refetch = useCallback(async () => {
    if (!cleanId) {
      return null;
    }
    return store.fetchAppointmentById(cleanId, { force: true });
  }, [store, cleanId]);

  return {
    appointment: entry?.data ?? null,
    queryKey,
    isLoading: entry?.isLoading ?? false,
    isStale: entry?.isStale ?? false,
    error: entry?.error ?? null,
    errorStatus: entry?.errorStatus ?? null,
    refetch,
    store,
  };
}

export function useAppointmentAvailability(
  targetDate: string | null | undefined,
  durationMinutes?: number | null,
  options: UseAppointmentsOptions = {}
): {
  availability: AppointmentAvailabilityResponse | null;
  queryKey: string;
  isLoading: boolean;
  isStale: boolean;
  error: string | null;
  errorStatus: number | null;
  refetch: () => Promise<AppointmentAvailabilityResponse | null>;
  store: AppointmentStore;
} {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedAppointmentStore(options);

  const cleanDate = targetDate?.trim() || "";
  const queryKey = buildAvailabilityQueryKey(
    businessId,
    cleanDate,
    durationMinutes
  );

  const state: AppointmentState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  useEffect(() => {
    if (!enabled || !businessId || !cleanDate) {
      return;
    }
    if (store.getBusinessId() !== businessId) {
      store.setBusinessId(businessId, false);
    }
    void store.fetchAvailability(cleanDate, durationMinutes).catch(() => {});
  }, [enabled, businessId, cleanDate, durationMinutes, store, queryKey]);

  const entry = state.availabilityQueries[queryKey];

  const refetch = useCallback(async () => {
    if (!cleanDate) {
      return null;
    }
    return store.fetchAvailability(cleanDate, durationMinutes, { force: true });
  }, [store, cleanDate, durationMinutes]);

  return {
    availability: entry?.data ?? null,
    queryKey,
    isLoading: entry?.isLoading ?? false,
    isStale: entry?.isStale ?? false,
    error: entry?.error ?? null,
    errorStatus: entry?.errorStatus ?? null,
    refetch,
    store,
  };
}

export function useBookingSettings(options: UseAppointmentsOptions = {}): {
  settings: BusinessBookingSettings | null;
  isLoading: boolean;
  isSaving: boolean;
  isStale: boolean;
  error: string | null;
  errorStatus: number | null;
  saveError: string | null;
  saveErrorStatus: number | null;
  refetch: () => Promise<BusinessBookingSettings | null>;
  updateSettings: (
    payload: BusinessBookingSettingsUpdatePayload
  ) => Promise<BusinessBookingSettings>;
  clearErrors: () => void;
  store: AppointmentStore;
} {
  const { enabled = true } = options;
  const { store, businessId } = useResolvedAppointmentStore(options);

  const state: AppointmentState = useSyncExternalStore(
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
    void store.fetchBookingSettings().catch(() => {});
  }, [enabled, businessId, store]);

  const refetch = useCallback(async () => {
    return store.fetchBookingSettings({ force: true });
  }, [store]);

  const updateSettings = useCallback(
    async (payload: BusinessBookingSettingsUpdatePayload) => {
      return store.updateBookingSettings(payload);
    },
    [store]
  );

  const clearErrors = useCallback(() => {
    store.clearErrors();
  }, [store]);

  return {
    settings: state.bookingSettings.data,
    isLoading: state.bookingSettings.isLoading,
    isSaving: state.isSavingSettings,
    isStale: state.bookingSettings.isStale,
    error: state.bookingSettings.error,
    errorStatus: state.bookingSettings.errorStatus,
    saveError: state.settingsSaveError,
    saveErrorStatus: state.settingsSaveErrorStatus,
    refetch,
    updateSettings,
    clearErrors,
    store,
  };
}

export function useAppointmentMutations(options: UseAppointmentsOptions = {}): {
  createAppointment: (
    payload: AppointmentCreatePayload,
    mutationOptions?: { refetchActiveList?: boolean }
  ) => Promise<Appointment>;
  updateAppointment: (
    appointmentId: string,
    payload: AppointmentUpdatePayload,
    mutationOptions?: { refetchActiveList?: boolean }
  ) => Promise<Appointment>;
  cancelAppointment: (
    appointmentId: string,
    mutationOptions?: { refetchActiveList?: boolean }
  ) => Promise<Appointment>;
  isMutating: boolean;
  mutatingAppointmentId: string | null;
  error: string | null;
  errorStatus: number | null;
  clearError: () => void;
  store: AppointmentStore;
} {
  const { store } = useResolvedAppointmentStore(options);

  const state: AppointmentState = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  const createAppointment = useCallback(
    async (
      payload: AppointmentCreatePayload,
      mutationOptions?: { refetchActiveList?: boolean }
    ) => {
      return store.createAppointment(payload, mutationOptions);
    },
    [store]
  );

  const updateAppointment = useCallback(
    async (
      appointmentId: string,
      payload: AppointmentUpdatePayload,
      mutationOptions?: { refetchActiveList?: boolean }
    ) => {
      return store.updateAppointment(appointmentId, payload, mutationOptions);
    },
    [store]
  );

  const cancelAppointment = useCallback(
    async (
      appointmentId: string,
      mutationOptions?: { refetchActiveList?: boolean }
    ) => {
      return store.cancelAppointment(appointmentId, mutationOptions);
    },
    [store]
  );

  const clearError = useCallback(() => {
    store.clearErrors();
  }, [store]);

  return {
    createAppointment,
    updateAppointment,
    cancelAppointment,
    isMutating: state.isMutating,
    mutatingAppointmentId: state.mutatingAppointmentId,
    error: state.mutationError,
    errorStatus: state.mutationErrorStatus,
    clearError,
    store,
  };
}
