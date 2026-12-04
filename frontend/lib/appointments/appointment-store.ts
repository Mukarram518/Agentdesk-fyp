/**
 * AgentDesk Appointment & Booking Settings State Store.
 * Observable, tenant-scoped state store managing Appointment lists, details,
 * availability lookups, owner booking settings, and mutations.
 *
 * Guarantees:
 * 1. Business-tenant isolation (wipes all caches and increments epoch on switch/logout).
 * 2. Deterministic query keys incorporating filters, allowlisted sort, and pagination.
 * 3. In-flight request deduplication and stale-response protection via tenantEpoch.
 * 4. Automatic cache patching + stale marking / refetch after mutations.
 * 5. SSR-safe cached snapshots for React 19 `useSyncExternalStore`.
 */

import type {
  Appointment,
  AppointmentAvailabilityResponse,
  AppointmentCreatePayload,
  AppointmentFilters,
  AppointmentListResponse,
  AppointmentSortField,
  AppointmentStatus,
  AppointmentUpdatePayload,
  BusinessBookingSettings,
  BusinessBookingSettingsUpdatePayload,
} from "@/types/appointments";
import type { SortOrder } from "@/types/leads";
import {
  apiClient,
  ApiHttpError,
  isApiClientError,
  type ApiClient,
} from "@/lib/api/client";
import {
  cancelAppointment as apiCancelAppointment,
  createAppointment as apiCreateAppointment,
  getAppointment as apiGetAppointment,
  getAppointmentAvailability as apiGetAppointmentAvailability,
  getAppointments as apiGetAppointments,
  getBookingSettings as apiGetBookingSettings,
  updateAppointment as apiUpdateAppointment,
  updateBookingSettings as apiUpdateBookingSettings,
} from "@/lib/api/appointments";

export interface NormalizedAppointmentFilters {
  status: AppointmentStatus | null;
  date_from: string | null;
  date_to: string | null;
  sort: AppointmentSortField;
  order: SortOrder;
  limit: number;
  offset: number;
}

export const DEFAULT_APPOINTMENT_FILTERS: Readonly<NormalizedAppointmentFilters> =
  Object.freeze({
    status: null,
    date_from: null,
    date_to: null,
    sort: "scheduled_at",
    order: "asc",
    limit: 50,
    offset: 0,
  });

export interface AppointmentListCacheEntry {
  data: AppointmentListResponse | null;
  isLoading: boolean;
  error: string | null;
  errorStatus: number | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface AppointmentDetailCacheEntry {
  data: Appointment | null;
  isLoading: boolean;
  error: string | null;
  errorStatus: number | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface AvailabilityCacheEntry {
  data: AppointmentAvailabilityResponse | null;
  isLoading: boolean;
  error: string | null;
  errorStatus: number | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface BookingSettingsCacheEntry {
  data: BusinessBookingSettings | null;
  isLoading: boolean;
  error: string | null;
  errorStatus: number | null;
  isStale: boolean;
  updatedAt: number | null;
}

export interface AppointmentState {
  listQueries: Record<string, AppointmentListCacheEntry>;
  detailQueries: Record<string, AppointmentDetailCacheEntry>;
  availabilityQueries: Record<string, AvailabilityCacheEntry>;
  bookingSettings: BookingSettingsCacheEntry;
  activeListQueryKey: string | null;
  activeFilters: NormalizedAppointmentFilters;
  isMutating: boolean;
  mutatingAppointmentId: string | null;
  mutationError: string | null;
  mutationErrorStatus: number | null;
  isSavingSettings: boolean;
  settingsSaveError: string | null;
  settingsSaveErrorStatus: number | null;
}

const INITIAL_BOOKING_SETTINGS_ENTRY: BookingSettingsCacheEntry = Object.freeze({
  data: null,
  isLoading: false,
  error: null,
  errorStatus: null,
  isStale: false,
  updatedAt: null,
});

export const INITIAL_APPOINTMENT_STATE: AppointmentState = Object.freeze({
  listQueries: Object.freeze({}),
  detailQueries: Object.freeze({}),
  availabilityQueries: Object.freeze({}),
  bookingSettings: INITIAL_BOOKING_SETTINGS_ENTRY,
  activeListQueryKey: null,
  activeFilters: DEFAULT_APPOINTMENT_FILTERS,
  isMutating: false,
  mutatingAppointmentId: null,
  mutationError: null,
  mutationErrorStatus: null,
  isSavingSettings: false,
  settingsSaveError: null,
  settingsSaveErrorStatus: null,
});

export function normalizeAppointmentFilters(
  filters?: AppointmentFilters
): NormalizedAppointmentFilters {
  return {
    status: filters?.status ?? null,
    date_from: filters?.date_from ?? null,
    date_to: filters?.date_to ?? null,
    sort: filters?.sort ?? "scheduled_at",
    order: filters?.order ?? "asc",
    limit: filters?.limit ?? 50,
    offset: filters?.offset ?? 0,
  };
}

export function toApiAppointmentFilters(
  filters: NormalizedAppointmentFilters
): AppointmentFilters {
  const result: AppointmentFilters = {
    sort: filters.sort,
    order: filters.order,
    limit: filters.limit,
    offset: filters.offset,
  };
  if (filters.status) {
    result.status = filters.status;
  }
  if (filters.date_from) {
    result.date_from = filters.date_from;
  }
  if (filters.date_to) {
    result.date_to = filters.date_to;
  }
  return result;
}

export function buildAppointmentListQueryKey(
  businessId: string | null | undefined,
  filters?: AppointmentFilters
): string {
  const normalized = normalizeAppointmentFilters(filters);
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  return `appointments:${scopedBiz}:list:${JSON.stringify([
    normalized.status,
    normalized.date_from,
    normalized.date_to,
    normalized.sort,
    normalized.order,
    normalized.limit,
    normalized.offset,
  ])}`;
}

export function buildAppointmentDetailQueryKey(
  businessId: string | null | undefined,
  appointmentId: string | null | undefined
): string {
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  const scopedId =
    appointmentId && appointmentId.trim() ? appointmentId.trim() : "none";
  return `appointments:${scopedBiz}:detail:${scopedId}`;
}

export function buildAvailabilityQueryKey(
  businessId: string | null | undefined,
  targetDate: string | null | undefined,
  durationMinutes?: number | null
): string {
  const scopedBiz = businessId && businessId.trim() ? businessId.trim() : "none";
  const scopedDate = targetDate && targetDate.trim() ? targetDate.trim() : "none";
  const scopedDur =
    typeof durationMinutes === "number" && durationMinutes > 0
      ? String(durationMinutes)
      : "default";
  return `appointments:${scopedBiz}:availability:${scopedDate}:${scopedDur}`;
}

/**
 * Extracts a safe, actionable message and optional HTTP status code from API errors.
 */
export function extractAppointmentApiError(
  error: unknown,
  fallback = "Unable to complete the appointment request."
): { message: string; status: number | null } {
  if (error instanceof ApiHttpError) {
    const status = typeof error.status === "number" ? error.status : null;
    let detailMessage: string | null = null;
    if (error.data && typeof error.data === "object") {
      const payload = error.data as Record<string, unknown>;
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        detailMessage = payload.detail.trim();
      } else if (Array.isArray(payload.detail) && payload.detail.length > 0) {
        const first = payload.detail[0];
        if (first && typeof first === "object" && "msg" in first) {
          detailMessage = String(first.msg);
        }
      } else if (typeof payload.message === "string" && payload.message.trim()) {
        detailMessage = payload.message.trim();
      }
    }

    if (status === 401) {
      return {
        message: detailMessage || "Your session has expired. Please sign in again.",
        status,
      };
    }
    if (status === 403) {
      return {
        message:
          detailMessage ||
          "Owner authorization is required to manage appointments and booking settings.",
        status,
      };
    }
    if (status === 404) {
      return {
        message: detailMessage || "Appointment or active workspace was not found.",
        status,
      };
    }
    if (status === 409) {
      return {
        message:
          detailMessage ||
          "This time slot conflicts with an existing active appointment.",
        status,
      };
    }
    if (status === 422) {
      return {
        message:
          detailMessage ||
          "Invalid appointment or booking settings data. Please review your inputs.",
        status,
      };
    }
    return {
      message: detailMessage || error.message || fallback,
      status,
    };
  }

  if (isApiClientError(error) || error instanceof Error) {
    return { message: error.message, status: null };
  }
  return { message: fallback, status: null };
}

export interface AppointmentStoreOptions {
  client?: ApiClient;
  businessId?: string | null;
}

export class AppointmentStore {
  private state: AppointmentState;
  private listeners = new Set<() => void>();
  private currentBusinessId: string | null = null;
  private tenantEpoch = 0;
  private client: ApiClient;
  private inFlightListFetches = new Map<
    string,
    Promise<AppointmentListResponse | null>
  >();
  private inFlightDetailFetches = new Map<string, Promise<Appointment | null>>();
  private inFlightAvailabilityFetches = new Map<
    string,
    Promise<AppointmentAvailabilityResponse | null>
  >();
  private inFlightSettingsFetch: Promise<BusinessBookingSettings | null> | null =
    null;

  constructor(options: AppointmentStoreOptions = {}) {
    this.client = options.client || apiClient;
    this.state = INITIAL_APPOINTMENT_STATE;
    this.currentBusinessId = options.businessId ?? null;
  }

  getSnapshot = (): AppointmentState => {
    return this.state;
  };

  getServerSnapshot = (): AppointmentState => {
    return INITIAL_APPOINTMENT_STATE;
  };

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private setState(partial: Partial<AppointmentState>): void {
    this.state = { ...this.state, ...partial };
    for (const listener of this.listeners) {
      listener();
    }
  }

  getBusinessId(): string | null {
    return this.currentBusinessId;
  }

  /**
   * Switches active business tenant and clears all cached appointment & settings data.
   */
  setBusinessId(newBusinessId: string | null, autoFetch = false): void {
    if (this.currentBusinessId === newBusinessId) {
      return;
    }

    this.tenantEpoch += 1;
    this.currentBusinessId = newBusinessId;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();
    this.inFlightAvailabilityFetches.clear();
    this.inFlightSettingsFetch = null;

    this.setState({
      ...INITIAL_APPOINTMENT_STATE,
    });

    if (autoFetch && newBusinessId) {
      void this.fetchAppointments(DEFAULT_APPOINTMENT_FILTERS).catch(() => {});
    }
  }

  setActiveFilters = (filters?: AppointmentFilters): string => {
    const normalized = normalizeAppointmentFilters(filters);
    const queryKey = buildAppointmentListQueryKey(
      this.currentBusinessId,
      normalized
    );
    this.setState({
      activeFilters: normalized,
      activeListQueryKey: queryKey,
    });
    return queryKey;
  };

  fetchAppointments = async (
    filters?: AppointmentFilters,
    options: { force?: boolean } = {}
  ): Promise<AppointmentListResponse | null> => {
    if (!this.currentBusinessId) {
      return null;
    }

    const { force = false } = options;
    const normalized = normalizeAppointmentFilters(
      filters ?? this.state.activeFilters
    );
    const queryKey = buildAppointmentListQueryKey(
      this.currentBusinessId,
      normalized
    );

    this.setState({
      activeFilters: normalized,
      activeListQueryKey: queryKey,
    });

    if (!force) {
      const existingInFlight = this.inFlightListFetches.get(queryKey);
      if (existingInFlight) {
        return existingInFlight;
      }

      const cached = this.state.listQueries[queryKey];
      if (cached && cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prevEntry = this.state.listQueries[queryKey];

    this.setState({
      listQueries: {
        ...this.state.listQueries,
        [queryKey]: {
          data: prevEntry?.data ?? null,
          isLoading: true,
          error: null,
          errorStatus: null,
          isStale: prevEntry?.isStale ?? false,
          updatedAt: prevEntry?.updatedAt ?? null,
        },
      },
    });

    const promise = (async (): Promise<AppointmentListResponse | null> => {
      try {
        const response = await apiGetAppointments(
          toApiAppointmentFilters(normalized),
          { client: this.client }
        );
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          listQueries: {
            ...this.state.listQueries,
            [queryKey]: {
              data: response,
              isLoading: false,
              error: null,
              errorStatus: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return response;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to load appointments."
        );
        const currentEntry = this.state.listQueries[queryKey];
        this.setState({
          listQueries: {
            ...this.state.listQueries,
            [queryKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: message,
              errorStatus: status,
              isStale: currentEntry?.isStale ?? false,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        throw err;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightListFetches.delete(queryKey);
        }
      }
    })();

    this.inFlightListFetches.set(queryKey, promise);
    return promise;
  };

  fetchAppointmentById = async (
    appointmentId: string,
    options: { force?: boolean } = {}
  ): Promise<Appointment | null> => {
    const cleanId = appointmentId.trim();
    if (!this.currentBusinessId || !cleanId) {
      return null;
    }

    const { force = false } = options;
    const detailKey = buildAppointmentDetailQueryKey(
      this.currentBusinessId,
      cleanId
    );

    if (!force) {
      const existingInFlight = this.inFlightDetailFetches.get(detailKey);
      if (existingInFlight) {
        return existingInFlight;
      }

      const cached = this.state.detailQueries[detailKey];
      if (cached && cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prevEntry = this.state.detailQueries[detailKey];

    this.setState({
      detailQueries: {
        ...this.state.detailQueries,
        [detailKey]: {
          data: prevEntry?.data ?? null,
          isLoading: true,
          error: null,
          errorStatus: null,
          isStale: prevEntry?.isStale ?? false,
          updatedAt: prevEntry?.updatedAt ?? null,
        },
      },
    });

    const promise = (async (): Promise<Appointment | null> => {
      try {
        const appointment = await apiGetAppointment(cleanId, {
          client: this.client,
        });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [detailKey]: {
              data: appointment,
              isLoading: false,
              error: null,
              errorStatus: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return appointment;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to load appointment details."
        );
        const currentEntry = this.state.detailQueries[detailKey];
        this.setState({
          detailQueries: {
            ...this.state.detailQueries,
            [detailKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: message,
              errorStatus: status,
              isStale: currentEntry?.isStale ?? false,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        throw err;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightDetailFetches.delete(detailKey);
        }
      }
    })();

    this.inFlightDetailFetches.set(detailKey, promise);
    return promise;
  };

  fetchAvailability = async (
    targetDate: string,
    durationMinutes?: number | null,
    options: { force?: boolean } = {}
  ): Promise<AppointmentAvailabilityResponse | null> => {
    const cleanDate = targetDate.trim();
    if (!this.currentBusinessId || !cleanDate) {
      return null;
    }

    const { force = false } = options;
    const availKey = buildAvailabilityQueryKey(
      this.currentBusinessId,
      cleanDate,
      durationMinutes
    );

    if (!force) {
      const existingInFlight = this.inFlightAvailabilityFetches.get(availKey);
      if (existingInFlight) {
        return existingInFlight;
      }

      const cached = this.state.availabilityQueries[availKey];
      if (cached && cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prevEntry = this.state.availabilityQueries[availKey];

    this.setState({
      availabilityQueries: {
        ...this.state.availabilityQueries,
        [availKey]: {
          data: prevEntry?.data ?? null,
          isLoading: true,
          error: null,
          errorStatus: null,
          isStale: prevEntry?.isStale ?? false,
          updatedAt: prevEntry?.updatedAt ?? null,
        },
      },
    });

    const promise = (async (): Promise<AppointmentAvailabilityResponse | null> => {
      try {
        const availability = await apiGetAppointmentAvailability(
          cleanDate,
          durationMinutes,
          { client: this.client }
        );
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          availabilityQueries: {
            ...this.state.availabilityQueries,
            [availKey]: {
              data: availability,
              isLoading: false,
              error: null,
              errorStatus: null,
              isStale: false,
              updatedAt: Date.now(),
            },
          },
        });
        return availability;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to load availability."
        );
        const currentEntry = this.state.availabilityQueries[availKey];
        this.setState({
          availabilityQueries: {
            ...this.state.availabilityQueries,
            [availKey]: {
              data: currentEntry?.data ?? null,
              isLoading: false,
              error: message,
              errorStatus: status,
              isStale: currentEntry?.isStale ?? false,
              updatedAt: currentEntry?.updatedAt ?? null,
            },
          },
        });
        throw err;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightAvailabilityFetches.delete(availKey);
        }
      }
    })();

    this.inFlightAvailabilityFetches.set(availKey, promise);
    return promise;
  };

  fetchBookingSettings = async (
    options: { force?: boolean } = {}
  ): Promise<BusinessBookingSettings | null> => {
    if (!this.currentBusinessId) {
      return null;
    }

    const { force = false } = options;
    if (!force) {
      if (this.inFlightSettingsFetch) {
        return this.inFlightSettingsFetch;
      }
      const cached = this.state.bookingSettings;
      if (cached.data !== null && !cached.isStale && !cached.isLoading) {
        return cached.data;
      }
    }

    const requestEpoch = this.tenantEpoch;
    const prev = this.state.bookingSettings;

    this.setState({
      bookingSettings: {
        data: prev.data,
        isLoading: true,
        error: null,
        errorStatus: null,
        isStale: prev.isStale,
        updatedAt: prev.updatedAt,
      },
    });

    const promise = (async (): Promise<BusinessBookingSettings | null> => {
      try {
        const settings = await apiGetBookingSettings({ client: this.client });
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        this.setState({
          bookingSettings: {
            data: settings,
            isLoading: false,
            error: null,
            errorStatus: null,
            isStale: false,
            updatedAt: Date.now(),
          },
        });
        return settings;
      } catch (err: unknown) {
        if (requestEpoch !== this.tenantEpoch) {
          return null;
        }
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to load booking settings."
        );
        const current = this.state.bookingSettings;
        this.setState({
          bookingSettings: {
            data: current.data,
            isLoading: false,
            error: message,
            errorStatus: status,
            isStale: current.isStale,
            updatedAt: current.updatedAt,
          },
        });
        throw err;
      } finally {
        if (requestEpoch === this.tenantEpoch) {
          this.inFlightSettingsFetch = null;
        }
      }
    })();

    this.inFlightSettingsFetch = promise;
    return promise;
  };

  private markListsAndAvailabilityStale(patchedAppointment?: Appointment): {
    nextListQueries: Record<string, AppointmentListCacheEntry>;
    nextDetailQueries: Record<string, AppointmentDetailCacheEntry>;
    nextAvailabilityQueries: Record<string, AvailabilityCacheEntry>;
  } {
    const nextListQueries: Record<string, AppointmentListCacheEntry> = {};
    for (const [key, entry] of Object.entries(this.state.listQueries)) {
      if (!entry.data) {
        nextListQueries[key] = { ...entry, isStale: true };
        continue;
      }
      const items = patchedAppointment
        ? entry.data.items.map((item) =>
            item.id === patchedAppointment.id ? patchedAppointment : item
          )
        : entry.data.items;
      nextListQueries[key] = {
        ...entry,
        data: { ...entry.data, items },
        isStale: true,
      };
    }

    const nextDetailQueries: Record<string, AppointmentDetailCacheEntry> = {
      ...this.state.detailQueries,
    };
    if (patchedAppointment) {
      const detailKey = buildAppointmentDetailQueryKey(
        this.currentBusinessId,
        patchedAppointment.id
      );
      nextDetailQueries[detailKey] = {
        data: patchedAppointment,
        isLoading: false,
        error: null,
        errorStatus: null,
        isStale: false,
        updatedAt: Date.now(),
      };
    }

    const nextAvailabilityQueries: Record<string, AvailabilityCacheEntry> = {};
    for (const [key, entry] of Object.entries(this.state.availabilityQueries)) {
      nextAvailabilityQueries[key] = { ...entry, isStale: true };
    }

    return {
      nextListQueries,
      nextDetailQueries,
      nextAvailabilityQueries,
    };
  }

  createAppointment = async (
    payload: AppointmentCreatePayload,
    options: { refetchActiveList?: boolean } = {}
  ): Promise<Appointment> => {
    const { refetchActiveList = true } = options;
    const requestEpoch = this.tenantEpoch;

    this.setState({
      isMutating: true,
      mutatingAppointmentId: "__create__",
      mutationError: null,
      mutationErrorStatus: null,
    });

    try {
      const created = await apiCreateAppointment(payload, {
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return created;
      }

      const {
        nextListQueries,
        nextDetailQueries,
        nextAvailabilityQueries,
      } = this.markListsAndAvailabilityStale(created);

      this.setState({
        listQueries: nextListQueries,
        detailQueries: nextDetailQueries,
        availabilityQueries: nextAvailabilityQueries,
        isMutating: false,
        mutatingAppointmentId: null,
        mutationError: null,
        mutationErrorStatus: null,
      });

      if (
        refetchActiveList &&
        this.currentBusinessId &&
        this.state.activeListQueryKey
      ) {
        await this.fetchAppointments(this.state.activeFilters, { force: true });
      }

      return created;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to create appointment."
        );
        this.setState({
          isMutating: false,
          mutatingAppointmentId: null,
          mutationError: message,
          mutationErrorStatus: status,
        });
      }
      throw err;
    }
  };

  updateAppointment = async (
    appointmentId: string,
    payload: AppointmentUpdatePayload,
    options: { refetchActiveList?: boolean } = {}
  ): Promise<Appointment> => {
    const { refetchActiveList = true } = options;
    const cleanId = appointmentId.trim();
    const requestEpoch = this.tenantEpoch;

    this.setState({
      isMutating: true,
      mutatingAppointmentId: cleanId,
      mutationError: null,
      mutationErrorStatus: null,
    });

    try {
      const updated = await apiUpdateAppointment(cleanId, payload, {
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return updated;
      }

      const {
        nextListQueries,
        nextDetailQueries,
        nextAvailabilityQueries,
      } = this.markListsAndAvailabilityStale(updated);

      this.setState({
        listQueries: nextListQueries,
        detailQueries: nextDetailQueries,
        availabilityQueries: nextAvailabilityQueries,
        isMutating: false,
        mutatingAppointmentId: null,
        mutationError: null,
        mutationErrorStatus: null,
      });

      if (
        refetchActiveList &&
        this.currentBusinessId &&
        this.state.activeListQueryKey
      ) {
        await this.fetchAppointments(this.state.activeFilters, { force: true });
      }

      return updated;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to update appointment."
        );
        this.setState({
          isMutating: false,
          mutatingAppointmentId: null,
          mutationError: message,
          mutationErrorStatus: status,
        });
      }
      throw err;
    }
  };

  cancelAppointment = async (
    appointmentId: string,
    options: { refetchActiveList?: boolean } = {}
  ): Promise<Appointment> => {
    const { refetchActiveList = true } = options;
    const cleanId = appointmentId.trim();
    const requestEpoch = this.tenantEpoch;

    this.setState({
      isMutating: true,
      mutatingAppointmentId: cleanId,
      mutationError: null,
      mutationErrorStatus: null,
    });

    try {
      const cancelled = await apiCancelAppointment(cleanId, {
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return cancelled;
      }

      const {
        nextListQueries,
        nextDetailQueries,
        nextAvailabilityQueries,
      } = this.markListsAndAvailabilityStale(cancelled);

      this.setState({
        listQueries: nextListQueries,
        detailQueries: nextDetailQueries,
        availabilityQueries: nextAvailabilityQueries,
        isMutating: false,
        mutatingAppointmentId: null,
        mutationError: null,
        mutationErrorStatus: null,
      });

      if (
        refetchActiveList &&
        this.currentBusinessId &&
        this.state.activeListQueryKey
      ) {
        await this.fetchAppointments(this.state.activeFilters, { force: true });
      }

      return cancelled;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to cancel appointment."
        );
        this.setState({
          isMutating: false,
          mutatingAppointmentId: null,
          mutationError: message,
          mutationErrorStatus: status,
        });
      }
      throw err;
    }
  };

  updateBookingSettings = async (
    payload: BusinessBookingSettingsUpdatePayload
  ): Promise<BusinessBookingSettings> => {
    const requestEpoch = this.tenantEpoch;

    this.setState({
      isSavingSettings: true,
      settingsSaveError: null,
      settingsSaveErrorStatus: null,
    });

    try {
      const updated = await apiUpdateBookingSettings(payload, {
        client: this.client,
      });
      if (requestEpoch !== this.tenantEpoch) {
        return updated;
      }

      const nextAvailabilityQueries: Record<string, AvailabilityCacheEntry> = {};
      for (const [key, entry] of Object.entries(this.state.availabilityQueries)) {
        nextAvailabilityQueries[key] = { ...entry, isStale: true };
      }

      this.setState({
        bookingSettings: {
          data: updated,
          isLoading: false,
          error: null,
          errorStatus: null,
          isStale: false,
          updatedAt: Date.now(),
        },
        availabilityQueries: nextAvailabilityQueries,
        isSavingSettings: false,
        settingsSaveError: null,
        settingsSaveErrorStatus: null,
      });
      return updated;
    } catch (err: unknown) {
      if (requestEpoch === this.tenantEpoch) {
        const { message, status } = extractAppointmentApiError(
          err,
          "Failed to save booking settings."
        );
        this.setState({
          isSavingSettings: false,
          settingsSaveError: message,
          settingsSaveErrorStatus: status,
        });
      }
      throw err;
    }
  };

  clearErrors = (): void => {
    if (
      this.state.mutationError !== null ||
      this.state.settingsSaveError !== null
    ) {
      this.setState({
        mutationError: null,
        mutationErrorStatus: null,
        settingsSaveError: null,
        settingsSaveErrorStatus: null,
      });
    }
  };

  reset = (): void => {
    this.tenantEpoch += 1;
    this.inFlightListFetches.clear();
    this.inFlightDetailFetches.clear();
    this.inFlightAvailabilityFetches.clear();
    this.inFlightSettingsFetch = null;
    this.setState({ ...INITIAL_APPOINTMENT_STATE });
  };
}
