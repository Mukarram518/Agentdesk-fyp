"use client";

import React, { useCallback, useState } from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  AppointmentsIcon,
  CheckCircleIcon,
  CloseIcon,
  PlusIcon,
  RefreshIcon,
  SettingsIcon,
} from "@/components/ui/icons";
import {
  DEFAULT_APPOINTMENT_FILTERS,
  type AppointmentStore,
} from "@/lib/appointments/appointment-store";
import {
  useAppointmentAvailability,
  useAppointmentMutations,
  useAppointments,
  useBookingSettings,
} from "@/lib/appointments/use-appointments";
import type {
  Appointment,
  AppointmentCreatePayload,
  AppointmentFilters,
  AppointmentStatus,
  AppointmentUpdatePayload,
} from "@/types/appointments";
import { AppointmentCalendarView } from "./AppointmentCalendarView";
import { AppointmentCancelDialog } from "./AppointmentCancelDialog";
import { AppointmentCreateModal } from "./AppointmentCreateModal";
import { AppointmentDetailDrawer } from "./AppointmentDetailDrawer";
import { AppointmentFiltersBar } from "./AppointmentFiltersBar";
import { AppointmentPagination } from "./AppointmentPagination";
import { AppointmentSummaryCards } from "./AppointmentSummaryCards";
import { AppointmentTable } from "./AppointmentTable";
import {
  APPOINTMENT_STATUS_META,
  getDateKeyInTimezone,
  getTodayDateKeyInTimezone,
  hasActiveAppointmentFilters,
  resolveSafeTimeZone,
} from "./appointment-formatters";

export interface AppointmentsViewProps {
  businessId?: string | null;
  businessName?: string | null;
  store?: AppointmentStore;
  autoFetch?: boolean;
}

/**
 * Interactive Owner Appointments Workspace coordinating list/calendar views,
 * filters, pagination, Option B lifecycle actions, rescheduling, and new bookings.
 */
export function AppointmentsView({
  businessId,
  businessName,
  store,
  autoFetch = true,
}: AppointmentsViewProps) {
  const [viewMode, setViewMode] = useState<"list" | "calendar">("list");
  const [activeFilters, setActiveFilters] = useState<AppointmentFilters>(() => ({
    ...DEFAULT_APPOINTMENT_FILTERS,
  }));
  const [selectedAppointmentId, setSelectedAppointmentId] = useState<
    string | null
  >(null);
  const [cancelCandidateId, setCancelCandidateId] = useState<string | null>(
    null
  );
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);
  const [prefilledSlotIso, setPrefilledSlotIso] = useState<string | null>(null);
  const [statusFeedback, setStatusFeedback] = useState<string | null>(null);

  const { settings } = useBookingSettings({
    businessId,
    store,
    enabled: autoFetch,
  });

  const businessTimezone = resolveSafeTimeZone(settings?.timezone);
  const defaultDuration = settings?.default_appointment_duration_minutes ?? 30;

  const [selectedDate, setSelectedDate] = useState<string>(() =>
    getTodayDateKeyInTimezone(businessTimezone)
  );
  const [availLookup, setAvailLookup] = useState<{
    date: string;
    duration?: number;
  }>(() => ({ date: getTodayDateKeyInTimezone(businessTimezone) }));

  const {
    appointments,
    total,
    limit,
    offset,
    isLoading,
    error: listError,
    refetch,
  } = useAppointments(activeFilters, {
    businessId,
    store,
    enabled: autoFetch,
  });

  const activeAvailDate =
    viewMode === "calendar" ? selectedDate : availLookup.date;
  const activeAvailDuration =
    viewMode === "calendar" ? undefined : availLookup.duration;

  const {
    availability,
    isLoading: isAvailabilityLoading,
    error: availabilityError,
    refetch: refetchAvailability,
  } = useAppointmentAvailability(activeAvailDate, activeAvailDuration, {
    businessId,
    store,
    enabled:
      autoFetch &&
      (viewMode === "calendar" ||
        isCreateModalOpen ||
        selectedAppointmentId !== null),
  });

  const {
    createAppointment,
    updateAppointment,
    cancelAppointment,
    isMutating,
    mutatingAppointmentId,
    error: mutationError,
    clearError: clearMutationError,
  } = useAppointmentMutations({ businessId, store });

  const filtersAreActive = hasActiveAppointmentFilters(activeFilters);

  const selectedAppointment: Appointment | null =
    selectedAppointmentId !== null
      ? appointments.find((a) => a.id === selectedAppointmentId) ?? null
      : null;

  const cancelCandidate: Appointment | null =
    cancelCandidateId !== null
      ? appointments.find((a) => a.id === cancelCandidateId) ?? null
      : null;

  const handleFetchAvailability = useCallback(
    (dateYmd: string, durationMinutes?: number) => {
      setAvailLookup({ date: dateYmd, duration: durationMinutes });
      if (store && businessId) {
        void store.fetchAvailability(dateYmd, durationMinutes).catch(() => {});
      }
    },
    [store, businessId]
  );

  const handleApplyFilters = (nextFilters: AppointmentFilters) => {
    setStatusFeedback(null);
    clearMutationError();
    setActiveFilters({
      ...nextFilters,
      offset: 0,
    });
  };

  const handleResetFilters = () => {
    setStatusFeedback(null);
    clearMutationError();
    setActiveFilters({ ...DEFAULT_APPOINTMENT_FILTERS });
  };

  const handlePageChange = (nextOffset: number) => {
    setStatusFeedback(null);
    setActiveFilters((prev) => ({
      ...prev,
      offset: Math.max(0, nextOffset),
    }));
  };

  const handleStatusAction = async (
    appointmentId: string,
    nextStatus: AppointmentStatus
  ) => {
    setStatusFeedback(null);
    clearMutationError();
    try {
      await updateAppointment(appointmentId, { status: nextStatus });
      const label = APPOINTMENT_STATUS_META[nextStatus]?.label || nextStatus;
      setStatusFeedback(`Appointment updated to ${label}.`);
    } catch {
      // Surfacing via mutationError banner
    }
  };

  const handleUpdateInDrawer = async (
    appointmentId: string,
    payload: AppointmentUpdatePayload
  ) => {
    setStatusFeedback(null);
    clearMutationError();
    try {
      const updated = await updateAppointment(appointmentId, payload);
      const label =
        APPOINTMENT_STATUS_META[updated.status]?.label || updated.status;
      setStatusFeedback(`Appointment updated (${label}).`);
    } catch {
      // Surfacing via mutationError inside drawer
    }
  };

  const handleRequestCancel = (appointmentId: string) => {
    setStatusFeedback(null);
    clearMutationError();
    setCancelCandidateId(appointmentId);
  };

  const handleCancelAction = async (appointmentId: string): Promise<boolean> => {
    setStatusFeedback(null);
    clearMutationError();
    try {
      await cancelAppointment(appointmentId);
      setCancelCandidateId(null);
      setStatusFeedback("Appointment cancelled and slot freed.");
      if (viewMode === "calendar") {
        void refetchAvailability();
      }
      return true;
    } catch {
      // Surfacing via mutationError without showing cancellation success
      return false;
    }
  };

  const handleCreateSubmit = async (payload: AppointmentCreatePayload) => {
    setStatusFeedback(null);
    clearMutationError();
    try {
      const created = await createAppointment(payload);
      setIsCreateModalOpen(false);
      setPrefilledSlotIso(null);
      const bookedDate = getDateKeyInTimezone(
        created.scheduled_at,
        businessTimezone
      );
      if (bookedDate) {
        setSelectedDate(bookedDate);
      }
      setStatusFeedback("Appointment created successfully.");
    } catch {
      // Surfacing via mutationError inside modal
    }
  };

  const handleBookSlotFromCalendar = (slotStartIso: string) => {
    clearMutationError();
    setPrefilledSlotIso(slotStartIso);
    setIsCreateModalOpen(true);
  };

  const handleOpenNewModal = () => {
    clearMutationError();
    setPrefilledSlotIso(null);
    setIsCreateModalOpen(true);
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 pb-4 border-b border-border-main">
        <div>
          <div className="flex items-center gap-2.5 flex-wrap">
            <h1 className="text-xl font-bold text-main-text tracking-tight flex items-center gap-2">
              <AppointmentsIcon className="w-5 h-5 text-cherry" />
              <span>Appointments</span>
            </h1>
            {businessName && (
              <Badge variant="cherry" className="text-[11px]">
                {businessName}
              </Badge>
            )}
            <Badge variant="outline" className="text-[11px]">
              Timezone: {businessTimezone}
            </Badge>
          </div>
          <p className="text-xs text-secondary-text mt-1">
            Manage customer bookings, availability slots, reschedules, and
            appointment statuses.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Link
            href="/appointments/settings"
            id="link-booking-settings"
            className="inline-flex items-center justify-center px-3 py-1.5 text-xs font-medium rounded-md border border-border-main hover:border-cherry/50 text-main-text hover:bg-cherry-soft transition"
          >
            <SettingsIcon className="w-3.5 h-3.5 mr-1.5" />
            Booking Settings
          </Link>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isLoading}
            onClick={() => void refetch()}
          >
            <RefreshIcon className="w-3.5 h-3.5 mr-1.5" />
            Refresh
          </Button>
          <Button
            type="button"
            variant="primary"
            size="sm"
            onClick={handleOpenNewModal}
          >
            <PlusIcon className="w-3.5 h-3.5 mr-1.5" />
            New Appointment
          </Button>
        </div>
      </div>

      {/* Feedback Banners */}
      {statusFeedback && (
        <div
          role="status"
          className="flex items-center justify-between gap-2 p-3 rounded-xl bg-status-success/10 border border-status-success/20 text-status-success text-xs"
        >
          <div className="flex items-center gap-2">
            <CheckCircleIcon className="w-4 h-4 shrink-0" />
            <span className="font-medium">{statusFeedback}</span>
          </div>
          <button
            type="button"
            onClick={() => setStatusFeedback(null)}
            className="text-status-success hover:opacity-75"
            aria-label="Dismiss notification"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {mutationError &&
        !isCreateModalOpen &&
        selectedAppointmentId === null &&
        cancelCandidate === null && (
        <div
          role="alert"
          className="flex items-center justify-between gap-2 p-3 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
        >
          <div className="flex items-center gap-2">
            <AlertCircleIcon className="w-4 h-4 shrink-0" />
            <span className="font-medium">{mutationError}</span>
          </div>
          <button
            type="button"
            onClick={clearMutationError}
            className="text-status-error hover:opacity-75"
            aria-label="Dismiss error"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {/* Summary Cards */}
      <AppointmentSummaryCards
        appointments={appointments}
        total={total}
        businessTimezone={businessTimezone}
        hasActiveFilters={filtersAreActive}
        isLoading={isLoading}
      />

      {/* View Mode Tabs */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          role="tablist"
          aria-label="Appointments view mode"
          className="inline-flex rounded-lg border border-border-main bg-white p-1 gap-1"
        >
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === "list"}
            onClick={() => setViewMode("list")}
            className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
              viewMode === "list"
                ? "bg-cherry text-white shadow-xs"
                : "text-secondary-text hover:text-main-text hover:bg-cherry-soft"
            }`}
          >
            List View
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={viewMode === "calendar"}
            onClick={() => setViewMode("calendar")}
            className={`px-3 py-1.5 rounded-md text-xs font-medium transition ${
              viewMode === "calendar"
                ? "bg-cherry text-white shadow-xs"
                : "text-secondary-text hover:text-main-text hover:bg-cherry-soft"
            }`}
          >
            Calendar & Slots
          </button>
        </div>
      </div>

      {/* Filters */}
      <AppointmentFiltersBar
        key={`${JSON.stringify(activeFilters)}:${businessTimezone}`}
        filters={activeFilters}
        businessTimezone={businessTimezone}
        isLoading={isLoading}
        onApply={handleApplyFilters}
        onReset={handleResetFilters}
      />

      {/* Main Content */}
      {viewMode === "list" ? (
        <>
          <AppointmentTable
            appointments={appointments}
            businessTimezone={businessTimezone}
            isLoading={isLoading}
            error={listError}
            hasActiveFilters={filtersAreActive}
            mutatingAppointmentId={mutatingAppointmentId}
            onRetry={() => void refetch()}
            onResetFilters={handleResetFilters}
            onSelectAppointment={(appt) => {
              clearMutationError();
              setSelectedAppointmentId(appt.id);
            }}
            onStatusAction={handleStatusAction}
            onCancelAction={handleRequestCancel}
            onCreateClick={handleOpenNewModal}
          />
          <AppointmentPagination
            total={total}
            limit={limit}
            offset={offset}
            currentCount={appointments.length}
            isLoading={isLoading}
            onPageChange={handlePageChange}
          />
        </>
      ) : (
        <AppointmentCalendarView
          appointments={appointments}
          selectedDate={selectedDate}
          businessTimezone={businessTimezone}
          availability={availability}
          isAvailabilityLoading={isAvailabilityLoading}
          availabilityError={availabilityError}
          onSelectDate={(dateYmd) => {
            setSelectedDate(dateYmd);
            handleFetchAvailability(dateYmd);
          }}
          onRetryAvailability={() => void refetchAvailability()}
          onSelectAppointment={(appt) => {
            clearMutationError();
            setSelectedAppointmentId(appt.id);
          }}
          onBookSlot={handleBookSlotFromCalendar}
        />
      )}

      {/* Detail & Option B Action Drawer */}
      <AppointmentDetailDrawer
        appointment={selectedAppointment}
        businessTimezone={businessTimezone}
        isOpen={selectedAppointment !== null}
        isMutating={isMutating}
        mutationError={mutationError}
        availability={availability}
        isAvailabilityLoading={isAvailabilityLoading}
        availabilityError={availabilityError}
        onClose={() => {
          clearMutationError();
          setSelectedAppointmentId(null);
        }}
        onFetchAvailability={handleFetchAvailability}
        onUpdateAppointment={handleUpdateInDrawer}
        onCancelAppointment={handleCancelAction}
      />

      {/* Owner Create Appointment Modal */}
      <AppointmentCreateModal
        isOpen={isCreateModalOpen}
        businessTimezone={businessTimezone}
        defaultDurationMinutes={defaultDuration}
        initialSlotIso={prefilledSlotIso}
        isSubmitting={isMutating}
        serverError={mutationError}
        availability={availability}
        isAvailabilityLoading={isAvailabilityLoading}
        availabilityError={availabilityError}
        onClose={() => {
          clearMutationError();
          setIsCreateModalOpen(false);
          setPrefilledSlotIso(null);
        }}
        onFetchAvailability={handleFetchAvailability}
        onSubmit={handleCreateSubmit}
      />

      {/* Row/Card Cancellation Confirmation Dialog */}
      <AppointmentCancelDialog
        appointment={cancelCandidate}
        businessTimezone={businessTimezone}
        isOpen={cancelCandidate !== null}
        isSubmitting={isMutating}
        error={mutationError}
        onConfirm={async () => {
          if (cancelCandidate) {
            await handleCancelAction(cancelCandidate.id);
          }
        }}
        onCancel={() => {
          if (!isMutating) {
            clearMutationError();
            setCancelCandidateId(null);
          }
        }}
      />
    </div>
  );
}
