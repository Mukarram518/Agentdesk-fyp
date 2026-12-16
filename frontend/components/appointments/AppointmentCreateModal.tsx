"use client";

import React, { useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import {
  AlertCircleIcon,
  AppointmentsIcon,
  CloseIcon,
} from "@/components/ui/icons";
import {
  CREATE_APPOINTMENT_STATUSES,
  type AppointmentAvailabilityResponse,
  type AppointmentCreatePayload,
  type CreateAppointmentStatus,
} from "@/types/appointments";
import {
  buildTimezoneAwareIso,
  formatAppointmentTime,
  getDateKeyInTimezone,
  getTodayDateKeyInTimezone,
} from "./appointment-formatters";
import {
  MAX_APPOINTMENT_DURATION_MINUTES,
  normalizePakistaniPhone,
  validateAndNormalizeEmail,
  validateAppointmentDuration,
} from "@/lib/validation/validators";

export interface AppointmentCreateModalProps {
  isOpen: boolean;
  businessTimezone: string;
  defaultDurationMinutes: number;
  initialSlotIso?: string | null;
  isSubmitting: boolean;
  serverError: string | null;
  availability: AppointmentAvailabilityResponse | null;
  isAvailabilityLoading: boolean;
  availabilityError: string | null;
  onClose: () => void;
  onFetchAvailability: (dateYmd: string, durationMinutes?: number) => void;
  onSubmit: (payload: AppointmentCreatePayload) => Promise<void>;
}

type AppointmentCreateModalContentProps = Omit<
  AppointmentCreateModalProps,
  "isOpen"
>;

function AppointmentCreateModalContent({
  businessTimezone,
  defaultDurationMinutes,
  initialSlotIso,
  isSubmitting,
  serverError,
  availability,
  isAvailabilityLoading,
  availabilityError,
  onClose,
  onFetchAvailability,
  onSubmit,
}: AppointmentCreateModalContentProps) {
  const initialDate = initialSlotIso
    ? getDateKeyInTimezone(initialSlotIso, businessTimezone)
    : getTodayDateKeyInTimezone(businessTimezone);
  const initialDuration =
    defaultDurationMinutes > 0 ? defaultDurationMinutes : 30;

  const [customerName, setCustomerName] = useState("");
  const [customerPhone, setCustomerPhone] = useState("");
  const [customerEmail, setCustomerEmail] = useState("");
  const [service, setService] = useState("");
  const [status, setStatus] = useState<CreateAppointmentStatus>("confirmed");
  const [targetDate, setTargetDate] = useState(initialDate);
  const [selectedSlotIso, setSelectedSlotIso] = useState(initialSlotIso || "");
  const [customTime, setCustomTime] = useState("");
  const [durationMinutes, setDurationMinutes] = useState<number>(
    initialDuration
  );
  const [validationError, setValidationError] = useState<string | null>(null);

  useEffect(() => {
    if (initialDate) {
      onFetchAvailability(initialDate, initialDuration);
    }
  }, [initialDate, initialDuration, onFetchAvailability]);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isSubmitting) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isSubmitting, onClose]);

  const handleDateChange = (nextDate: string) => {
    setTargetDate(nextDate);
    setSelectedSlotIso("");
    setValidationError(null);
    if (nextDate) {
      onFetchAvailability(nextDate, durationMinutes);
    }
  };

  const handleDurationChange = (val: string) => {
    const parsed = Number(val);
    if (Number.isInteger(parsed) && parsed > 0) {
      setDurationMinutes(parsed);
      setSelectedSlotIso("");
      if (targetDate) {
        onFetchAvailability(targetDate, parsed);
      }
    }
  };

  const handleFormSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setValidationError(null);

    const cleanName = customerName.trim();
    const cleanPhone = customerPhone.trim();
    const cleanEmail = customerEmail.trim();
    const cleanService = service.trim();

    if (!cleanName || cleanName.length < 2) {
      setValidationError("Customer name is required (at least 2 characters).");
      return;
    }
    if (!cleanPhone && !cleanEmail) {
      setValidationError(
        "Provide at least one contact method (phone number or email address)."
      );
      return;
    }

    let normalizedPhone: string | null = null;
    if (cleanPhone) {
      const phoneCheck = normalizePakistaniPhone(cleanPhone, "Customer phone number");
      if (!phoneCheck.isValid || !phoneCheck.normalized) {
        setValidationError(phoneCheck.error || "Please enter a valid Pakistani phone number.");
        return;
      }
      normalizedPhone = phoneCheck.normalized;
    }

    let normalizedEmail: string | null = null;
    if (cleanEmail) {
      const emailCheck = validateAndNormalizeEmail(cleanEmail, "Customer email");
      if (!emailCheck.isValid || !emailCheck.normalized) {
        setValidationError(emailCheck.error || "Please enter a valid email address.");
        return;
      }
      normalizedEmail = emailCheck.normalized;
    }

    const durationErr = validateAppointmentDuration(durationMinutes);
    if (durationErr) {
      setValidationError(durationErr);
      return;
    }

    let scheduledAtIso = selectedSlotIso;
    if (!scheduledAtIso && targetDate && customTime) {
      scheduledAtIso =
        buildTimezoneAwareIso(targetDate, customTime, businessTimezone) || "";
    }
    if (!scheduledAtIso) {
      setValidationError(
        "Choose an available time slot or specify a date and time."
      );
      return;
    }

    const payload: AppointmentCreatePayload = {
      customer_name: cleanName,
      customer_phone: normalizedPhone,
      customer_email: normalizedEmail,
      scheduled_at: scheduledAtIso,
      duration_minutes: durationMinutes,
      service: cleanService || null,
      status,
    };

    await onSubmit(payload);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/35 backdrop-blur-[1px]"
      role="dialog"
      aria-modal="true"
      aria-labelledby="create-appointment-title"
    >
      <div className="w-full max-w-xl bg-white rounded-2xl shadow-xl border border-border-main overflow-hidden max-h-[90vh] flex flex-col">
        <header className="px-6 py-4 border-b border-border-main bg-warm-ivory flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="w-9 h-9 rounded-lg bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center">
              <AppointmentsIcon className="w-4 h-4" />
            </div>
            <div>
              <h2
                id="create-appointment-title"
                className="text-sm font-semibold text-main-text"
              >
                New Appointment
              </h2>
              <p className="text-[11px] text-secondary-text">
                Business timezone: {businessTimezone}
              </p>
            </div>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={onClose}
            aria-label="Close new appointment modal"
          >
            <CloseIcon className="w-4 h-4" />
          </Button>
        </header>

        <form
          onSubmit={handleFormSubmit}
          className="flex-1 overflow-y-auto p-6 space-y-4 text-xs"
        >
          {(validationError || serverError) && (
            <div
              role="alert"
              className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error"
            >
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{validationError || serverError}</span>
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="sm:col-span-2">
              <label
                htmlFor="create-appt-name"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Customer Name *
              </label>
              <input
                id="create-appt-name"
                type="text"
                dir="auto"
                required
                value={customerName}
                onChange={(e) => setCustomerName(e.target.value)}
                placeholder="e.g. Ali Khan or علی خان"
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>

            <div>
              <label
                htmlFor="create-appt-phone"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Phone Number
              </label>
              <input
                id="create-appt-phone"
                type="tel"
                value={customerPhone}
                onChange={(e) => setCustomerPhone(e.target.value)}
                placeholder="+923001234567"
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>

            <div>
              <label
                htmlFor="create-appt-email"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Email Address
              </label>
              <input
                id="create-appt-email"
                type="email"
                value={customerEmail}
                onChange={(e) => setCustomerEmail(e.target.value)}
                placeholder="customer@example.com"
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>

            <div>
              <label
                htmlFor="create-appt-service"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Service
              </label>
              <input
                id="create-appt-service"
                type="text"
                dir="auto"
                value={service}
                onChange={(e) => setService(e.target.value)}
                placeholder="e.g. Dental Consultation"
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>

            <div>
              <label
                htmlFor="create-appt-status"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Initial Status
              </label>
              <select
                id="create-appt-status"
                value={status}
                onChange={(e) =>
                  setStatus(e.target.value as CreateAppointmentStatus)
                }
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              >
                {CREATE_APPOINTMENT_STATUSES.map((st) => (
                  <option key={st} value={st}>
                    {st === "confirmed" ? "Confirmed" : "Pending"}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label
                htmlFor="create-appt-date"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Date ({businessTimezone})
              </label>
              <input
                id="create-appt-date"
                type="date"
                value={targetDate}
                onChange={(e) => handleDateChange(e.target.value)}
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>

            <div>
              <label
                htmlFor="create-appt-duration"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Duration (minutes)
              </label>
              <input
                id="create-appt-duration"
                type="number"
                min={1}
                max={MAX_APPOINTMENT_DURATION_MINUTES}
                value={durationMinutes}
                onChange={(e) => handleDurationChange(e.target.value)}
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
            </div>
          </div>

          {/* Live Slot Picker */}
          <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
                Available Slots on {targetDate}
              </span>
              {selectedSlotIso && (
                <span className="text-[11px] font-semibold text-cherry">
                  Selected:{" "}
                  {formatAppointmentTime(selectedSlotIso, businessTimezone)}
                </span>
              )}
            </div>

            {isAvailabilityLoading && (
              <p className="text-secondary-text">Loading slots…</p>
            )}
            {availabilityError && (
              <p className="text-status-error">{availabilityError}</p>
            )}
            {!isAvailabilityLoading &&
              !availabilityError &&
              availability &&
              (!availability.is_open || availability.slots.length === 0) && (
                <p className="text-secondary-text">
                  {availability.is_open
                    ? "No open slots remain on this date."
                    : "Business is closed on this date. Configure hours in Booking Settings."}
                </p>
              )}
            {!isAvailabilityLoading &&
              availability &&
              availability.slots.length > 0 && (
                <div className="grid grid-cols-3 sm:grid-cols-4 gap-1.5 max-h-36 overflow-y-auto">
                  {availability.slots.map((slot) => {
                    const isSelected = selectedSlotIso === slot.start_at;
                    return (
                      <button
                        key={slot.start_at}
                        type="button"
                        onClick={() => {
                          setSelectedSlotIso(slot.start_at);
                          setCustomTime("");
                        }}
                        className={`px-2 py-1.5 rounded-md border text-[11px] font-medium transition ${
                          isSelected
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

            <div className="pt-2 border-t border-border-soft">
              <label
                htmlFor="create-appt-custom-time"
                className="block text-[11px] font-semibold text-secondary-text mb-1"
              >
                Or Custom Start Time ({businessTimezone})
              </label>
              <input
                id="create-appt-custom-time"
                type="time"
                value={customTime}
                onChange={(e) => {
                  setCustomTime(e.target.value);
                  setSelectedSlotIso("");
                }}
                className="w-full sm:w-48 px-3 py-1.5 rounded-lg border border-border-main bg-white text-main-text"
              />
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 pt-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" size="sm" disabled={isSubmitting}>
              {isSubmitting ? "Creating…" : "Create Appointment"}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}

/**
 * Accessible Owner Create-Appointment Modal with live availability slot picker.
 */
export function AppointmentCreateModal(props: AppointmentCreateModalProps) {
  const { isOpen, ...rest } = props;
  if (!isOpen) {
    return null;
  }
  return (
    <AppointmentCreateModalContent
      key={`${rest.initialSlotIso ?? "none"}:${rest.businessTimezone}`}
      {...rest}
    />
  );
}
