"use client";

import React, { useEffect, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  AppointmentsIcon,
  CloseIcon,
} from "@/components/ui/icons";
import {
  canCancelAppointment,
  canCompleteAppointment,
  canConfirmAppointment,
  canRescheduleAppointment,
  isTerminalAppointmentStatus,
  type Appointment,
  type AppointmentAvailabilityResponse,
  type AppointmentStatus,
  type AppointmentUpdatePayload,
} from "@/types/appointments";
import {
  buildTimezoneAwareIso,
  formatAppointmentDateTime,
  formatAppointmentTime,
  formatNullableAppointmentText,
  getAppointmentStatusMeta,
  getDateKeyInTimezone,
} from "./appointment-formatters";
import {
  MAX_APPOINTMENT_DURATION_MINUTES,
  validateAppointmentDuration,
} from "@/lib/validation/validators";
import { AppointmentCancelDialog } from "./AppointmentCancelDialog";

export interface AppointmentDetailDrawerProps {
  appointment: Appointment | null;
  businessTimezone: string;
  isOpen: boolean;
  isMutating: boolean;
  mutationError: string | null;
  availability: AppointmentAvailabilityResponse | null;
  isAvailabilityLoading: boolean;
  availabilityError: string | null;
  onClose: () => void;
  onFetchAvailability: (dateYmd: string, durationMinutes?: number) => void;
  onUpdateAppointment: (
    appointmentId: string,
    payload: AppointmentUpdatePayload
  ) => Promise<void>;
  onCancelAppointment: (appointmentId: string) => Promise<boolean | void>;
}

interface AppointmentDetailDrawerContentProps
  extends Omit<AppointmentDetailDrawerProps, "appointment" | "isOpen"> {
  appointment: Appointment;
}

function AppointmentDetailDrawerContent({
  appointment,
  businessTimezone,
  isMutating,
  mutationError,
  availability,
  isAvailabilityLoading,
  availabilityError,
  onClose,
  onFetchAvailability,
  onUpdateAppointment,
  onCancelAppointment,
}: AppointmentDetailDrawerContentProps) {
  const [isRescheduleOpen, setIsRescheduleOpen] = useState(false);
  const [rescheduleDate, setRescheduleDate] = useState(() =>
    getDateKeyInTimezone(appointment.scheduled_at, businessTimezone)
  );
  const [selectedSlotIso, setSelectedSlotIso] = useState("");
  const [customTime, setCustomTime] = useState("");
  const [durationMinutes, setDurationMinutes] = useState<number>(
    appointment.duration_minutes
  );
  const [localError, setLocalError] = useState<string | null>(null);
  const [isCancelConfirmOpen, setIsCancelConfirmOpen] = useState(false);

  const statusMeta = getAppointmentStatusMeta(appointment.status);
  const allowConfirm = canConfirmAppointment(appointment.status);
  const allowReschedule = canRescheduleAppointment(appointment.status);
  const allowComplete = canCompleteAppointment(appointment.status);
  const allowCancel = canCancelAppointment(appointment.status);
  const isTerminal = isTerminalAppointmentStatus(appointment.status);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isCancelConfirmOpen && !isMutating) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isCancelConfirmOpen, isMutating, onClose]);

  const handleOpenReschedule = () => {
    setLocalError(null);
    const nextOpen = !isRescheduleOpen;
    setIsRescheduleOpen(nextOpen);
    if (nextOpen && rescheduleDate) {
      onFetchAvailability(rescheduleDate, durationMinutes);
    }
  };

  const handleRescheduleDateChange = (nextDate: string) => {
    setRescheduleDate(nextDate);
    setSelectedSlotIso("");
    setLocalError(null);
    if (nextDate) {
      onFetchAvailability(nextDate, durationMinutes);
    }
  };

  const handleDurationChange = (nextVal: string) => {
    const parsed = Number(nextVal);
    if (
      Number.isInteger(parsed) &&
      parsed > 0 &&
      parsed <= MAX_APPOINTMENT_DURATION_MINUTES
    ) {
      setDurationMinutes(parsed);
      setSelectedSlotIso("");
      if (rescheduleDate && isRescheduleOpen) {
        onFetchAvailability(rescheduleDate, parsed);
      }
    }
  };

  const handleSubmitReschedule = async (e: React.FormEvent) => {
    e.preventDefault();
    setLocalError(null);

    const durationErr = validateAppointmentDuration(durationMinutes);
    if (durationErr) {
      setLocalError(durationErr);
      return;
    }

    let nextScheduledAt = selectedSlotIso;
    if (!nextScheduledAt && rescheduleDate && customTime) {
      nextScheduledAt =
        buildTimezoneAwareIso(rescheduleDate, customTime, businessTimezone) ||
        "";
    }
    if (!nextScheduledAt) {
      setLocalError(
        "Select an available slot or enter a valid time in business timezone."
      );
      return;
    }

    const payload: AppointmentUpdatePayload = {
      scheduled_at: nextScheduledAt,
    };
    if (durationMinutes !== appointment.duration_minutes) {
      payload.duration_minutes = durationMinutes;
    }

    await onUpdateAppointment(appointment.id, payload);
  };

  const handleStatusTransition = async (targetStatus: AppointmentStatus) => {
    setLocalError(null);
    await onUpdateAppointment(appointment.id, { status: targetStatus });
  };

  const handleCancelClick = () => {
    setLocalError(null);
    setIsCancelConfirmOpen(true);
  };

  const handleConfirmCancel = async () => {
    setLocalError(null);
    try {
      const outcome = await onCancelAppointment(appointment.id);
      if (outcome !== false) {
        setIsCancelConfirmOpen(false);
      }
    } catch (err: unknown) {
      setLocalError(
        err instanceof Error ? err.message : "Failed to cancel appointment."
      );
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/30 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="appointment-detail-title"
    >
      <div className="w-full max-w-lg bg-white h-full shadow-xl border-l border-border-main flex flex-col overflow-hidden">
        <header className="px-6 py-4 border-b border-border-main flex items-center justify-between gap-3 bg-warm-ivory">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="w-9 h-9 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center shrink-0">
              <AppointmentsIcon className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h2
                id="appointment-detail-title"
                className="text-sm font-semibold text-main-text truncate"
              >
                Appointment Details
              </h2>
              <p className="text-[11px] text-secondary-text">
                Timezone: {businessTimezone}
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onClose}
            aria-label="Close appointment details"
          >
            <CloseIcon className="w-4 h-4" />
          </Button>
        </header>

        <div className="flex-1 overflow-y-auto p-6 space-y-5">
          {(localError || mutationError) && (
            <div
              role="alert"
              className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
            >
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{localError || mutationError}</span>
            </div>
          )}

          {/* Core Details */}
          <div className="p-4 rounded-xl border border-border-main bg-warm-ivory/40 space-y-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Status</span>
              <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Customer</span>
              <span dir="auto" className="font-semibold text-main-text">
                {appointment.customer_name}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Phone</span>
              <span className="font-mono text-main-text">
                {formatNullableAppointmentText(appointment.customer_phone)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Email</span>
              <span className="text-main-text">
                {formatNullableAppointmentText(appointment.customer_email)}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Service</span>
              <span dir="auto" className="text-main-text font-medium">
                {formatNullableAppointmentText(appointment.service, "General")}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Scheduled Time</span>
              <span className="font-semibold text-main-text text-right">
                {formatAppointmentDateTime(
                  appointment.scheduled_at,
                  businessTimezone
                )}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Duration</span>
              <span className="text-main-text">
                {appointment.duration_minutes} minutes
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Source</span>
              <span className="text-main-text">
                {appointment.conversation_id
                  ? "Web Chat Assistant"
                  : "Owner Manual Booking"}
              </span>
            </div>
          </div>

          {/* Status Lifecycle Info */}
          {isTerminal && (
            <div
              data-testid="appointment-terminal-banner"
              className="p-3.5 rounded-xl border border-border-main bg-warm-ivory text-xs text-secondary-text"
            >
              This appointment is <strong>{appointment.status}</strong> and finalized. Further edits or reschedules are disabled.
            </div>
          )}

          {appointment.status === "rescheduled" && (
            <div
              data-testid="appointment-rescheduled-notice"
              className="p-3.5 rounded-xl border border-border-soft bg-cherry-soft/60 text-xs text-main-text"
            >
              Already rescheduled once. Under policy, it can only be marked{" "}
              <strong>Completed</strong> or <strong>Cancelled</strong>.
            </div>
          )}

          {appointment.status === "pending" && (
            <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/50 text-xs text-secondary-text">
              Pending appointments must be <strong>Confirmed</strong> before
              they can be rescheduled or completed.
            </div>
          )}

          {/* Option B Action Buttons */}
          {!isTerminal && (
            <div className="space-y-3">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-secondary-text">
                Available Actions
              </h3>
              <div className="flex flex-wrap gap-2">
                {allowConfirm && (
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    disabled={isMutating}
                    onClick={() => handleStatusTransition("confirmed")}
                  >
                    Confirm Appointment
                  </Button>
                )}
                {allowReschedule && (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    disabled={isMutating}
                    onClick={handleOpenReschedule}
                  >
                    {isRescheduleOpen ? "Hide Reschedule" : "Reschedule Slot"}
                  </Button>
                )}
                {allowComplete && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={isMutating}
                    onClick={() => handleStatusTransition("completed")}
                  >
                    Mark Completed
                  </Button>
                )}
                {allowCancel && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={isMutating}
                    onClick={handleCancelClick}
                    className="text-status-error hover:bg-status-error/10 hover:text-status-error"
                  >
                    Cancel Appointment
                  </Button>
                )}
              </div>
            </div>
          )}

          {/* Reschedule Availability Form (Confirmed Only) */}
          {allowReschedule && isRescheduleOpen && (
            <form
              onSubmit={handleSubmitReschedule}
              className="p-4 rounded-xl border border-cherry/30 bg-cherry-soft/30 space-y-4"
            >
              <h4 className="text-xs font-semibold text-main-text">
                Reschedule to New Slot ({businessTimezone})
              </h4>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label
                    htmlFor="resched-date"
                    className="block text-[11px] font-semibold text-secondary-text mb-1"
                  >
                    Target Date
                  </label>
                  <input
                    id="resched-date"
                    type="date"
                    value={rescheduleDate}
                    onChange={(e) => handleRescheduleDateChange(e.target.value)}
                    className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text"
                  />
                </div>
                <div>
                  <label
                    htmlFor="resched-duration"
                    className="block text-[11px] font-semibold text-secondary-text mb-1"
                  >
                    Duration (minutes)
                  </label>
                  <input
                    id="resched-duration"
                    type="number"
                    min={1}
                    max={MAX_APPOINTMENT_DURATION_MINUTES}
                    value={durationMinutes}
                    onChange={(e) => handleDurationChange(e.target.value)}
                    className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text"
                  />
                </div>
              </div>

              <div className="space-y-2">
                <span className="block text-[11px] font-semibold text-secondary-text">
                  Open Slots on {rescheduleDate}
                </span>
                {isAvailabilityLoading && (
                  <p className="text-xs text-secondary-text">
                    Checking availability…
                  </p>
                )}
                {availabilityError && (
                  <p className="text-xs text-status-error">
                    {availabilityError}
                  </p>
                )}
                {!isAvailabilityLoading &&
                  !availabilityError &&
                  availability &&
                  (!availability.is_open || availability.slots.length === 0) && (
                    <p className="text-xs text-secondary-text">
                      {availability.is_open
                        ? "No available slots for this date/duration."
                        : "Business is closed on this date."}
                    </p>
                  )}
                {!isAvailabilityLoading &&
                  availability &&
                  availability.slots.length > 0 && (
                    <div className="grid grid-cols-3 gap-1.5 max-h-40 overflow-y-auto">
                      {availability.slots.map((slot) => {
                        const selected = selectedSlotIso === slot.start_at;
                        return (
                          <button
                            key={slot.start_at}
                            type="button"
                            onClick={() => {
                              setSelectedSlotIso(slot.start_at);
                              setCustomTime("");
                            }}
                            className={`px-2 py-1.5 rounded-md border text-[11px] font-medium transition ${
                              selected
                                ? "bg-cherry text-white border-cherry"
                                : "bg-white border-border-main text-main-text hover:border-cherry"
                            }`}
                          >
                            {formatAppointmentTime(
                              slot.start_at,
                              availability.timezone || businessTimezone
                            )}
                          </button>
                        );
                      })}
                    </div>
                  )}
              </div>

              <div>
                <label
                  htmlFor="resched-custom-time"
                  className="block text-[11px] font-semibold text-secondary-text mb-1"
                >
                  Or Enter Time ({businessTimezone})
                </label>
                <input
                  id="resched-custom-time"
                  type="time"
                  value={customTime}
                  onChange={(e) => {
                    setCustomTime(e.target.value);
                    setSelectedSlotIso("");
                  }}
                  className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text"
                />
              </div>

              <div className="flex justify-end gap-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => setIsRescheduleOpen(false)}
                >
                  Cancel Edit
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  size="sm"
                  disabled={isMutating}
                >
                  {isMutating ? "Rescheduling…" : "Confirm Reschedule"}
                </Button>
              </div>
            </form>
          )}
        </div>
      </div>

      <AppointmentCancelDialog
        appointment={appointment}
        businessTimezone={businessTimezone}
        isOpen={isCancelConfirmOpen}
        isSubmitting={isMutating}
        error={localError || mutationError}
        onConfirm={handleConfirmCancel}
        onCancel={() => {
          if (!isMutating) {
            setIsCancelConfirmOpen(false);
          }
        }}
      />
    </div>
  );
}

/**
 * Accessible detail & Option B action drawer for inspecting, confirming,
 * rescheduling (confirmed only), completing, or cancelling a tenant appointment.
 */
export function AppointmentDetailDrawer(props: AppointmentDetailDrawerProps) {
  const { isOpen, appointment, ...rest } = props;
  if (!isOpen || !appointment) {
    return null;
  }
  return (
    <AppointmentDetailDrawerContent
      key={`${appointment.id}:${appointment.updated_at}:${rest.businessTimezone}`}
      appointment={appointment}
      {...rest}
    />
  );
}
