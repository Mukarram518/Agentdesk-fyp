"use client";

import React, { useMemo, useState } from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  AppointmentsIcon,
  CheckCircleIcon,
  CloseIcon,
  PlusIcon,
  SettingsIcon,
  TrashIcon,
} from "@/components/ui/icons";
import type { AppointmentStore } from "@/lib/appointments/appointment-store";
import type { GoogleCalendarStore } from "@/lib/appointments/google-calendar-store";
import { useBookingSettings } from "@/lib/appointments/use-appointments";
import {
  GoogleCalendarSettingsCard,
  type GoogleCalendarCallbackNotice,
} from "./GoogleCalendarSettingsCard";
import {
  WEEKDAY_KEYS,
  type BusinessBookingSettings,
  type BusinessBookingSettingsUpdatePayload,
  type OperatingHours,
  type WeekdayKey,
} from "@/types/appointments";
import {
  COMMON_TIMEZONE_PRESETS,
  createEmptyOperatingHours,
  getAvailableTimezones,
  validateBookingSettingsDraft,
  WEEKDAY_LABELS,
} from "./appointment-formatters";

export interface BookingSettingsViewProps {
  businessId?: string | null;
  businessName?: string | null;
  store?: AppointmentStore;
  calendarStore?: GoogleCalendarStore;
  autoFetch?: boolean;
  calendarCallbackNotice?: GoogleCalendarCallbackNotice | null;
  onDismissCalendarCallbackNotice?: () => void;
}

function cloneOperatingHours(source?: OperatingHours | null): OperatingHours {
  const base = createEmptyOperatingHours();
  if (!source) {
    return base;
  }
  for (const day of WEEKDAY_KEYS) {
    const entry = source[day];
    if (entry) {
      base[day] = {
        is_open: Boolean(entry.is_open),
        intervals: Array.isArray(entry.intervals)
          ? entry.intervals.map((iv) => ({
              open: iv.open || "09:00",
              close: iv.close || "17:00",
            }))
          : [],
      };
    }
  }
  return base;
}

interface BookingSettingsFormProps {
  initialSettings: BusinessBookingSettings | null;
  isSaving: boolean;
  saveError: string | null;
  onUpdateSettings: (
    payload: BusinessBookingSettingsUpdatePayload
  ) => Promise<BusinessBookingSettings>;
  onClearErrors: () => void;
}

function BookingSettingsForm({
  initialSettings,
  isSaving,
  saveError,
  onUpdateSettings,
  onClearErrors,
}: BookingSettingsFormProps) {
  const [timezone, setTimezone] = useState(
    () => initialSettings?.timezone || "Asia/Karachi"
  );
  const [defaultDuration, setDefaultDuration] = useState<string>(() =>
    String(initialSettings?.default_appointment_duration_minutes || 30)
  );
  const [operatingHours, setOperatingHours] = useState<OperatingHours>(() =>
    cloneOperatingHours(initialSettings?.operating_hours)
  );
  const [validationError, setValidationError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);

  const availableTimezones = useMemo(() => getAvailableTimezones(), []);

  const handleToggleDay = (day: WeekdayKey) => {
    setValidationError(null);
    setSaveSuccess(null);
    onClearErrors();
    setOperatingHours((prev) => {
      const current = prev[day];
      const nextOpen = !current.is_open;
      return {
        ...prev,
        [day]: {
          is_open: nextOpen,
          intervals:
            nextOpen && current.intervals.length === 0
              ? [{ open: "09:00", close: "17:00" }]
              : !nextOpen
                ? []
                : current.intervals,
        },
      };
    });
  };

  const handleAddInterval = (day: WeekdayKey) => {
    setValidationError(null);
    setSaveSuccess(null);
    setOperatingHours((prev) => ({
      ...prev,
      [day]: {
        is_open: true,
        intervals: [
          ...prev[day].intervals,
          { open: "14:00", close: "18:00" },
        ],
      },
    }));
  };

  const handleRemoveInterval = (day: WeekdayKey, index: number) => {
    setValidationError(null);
    setSaveSuccess(null);
    setOperatingHours((prev) => ({
      ...prev,
      [day]: {
        ...prev[day],
        intervals: prev[day].intervals.filter((_, i) => i !== index),
      },
    }));
  };

  const handleIntervalChange = (
    day: WeekdayKey,
    index: number,
    field: "open" | "close",
    value: string
  ) => {
    setValidationError(null);
    setSaveSuccess(null);
    setOperatingHours((prev) => ({
      ...prev,
      [day]: {
        ...prev[day],
        intervals: prev[day].intervals.map((iv, i) =>
          i === index ? { ...iv, [field]: value } : iv
        ),
      },
    }));
  };

  const handleCopyMondayToWeekdays = () => {
    setValidationError(null);
    setSaveSuccess(null);
    setOperatingHours((prev) => {
      const source = prev.monday;
      const clonedIntervals = source.intervals.map((iv) => ({ ...iv }));
      return {
        ...prev,
        tuesday: {
          is_open: source.is_open,
          intervals: clonedIntervals.map((iv) => ({ ...iv })),
        },
        wednesday: {
          is_open: source.is_open,
          intervals: clonedIntervals.map((iv) => ({ ...iv })),
        },
        thursday: {
          is_open: source.is_open,
          intervals: clonedIntervals.map((iv) => ({ ...iv })),
        },
        friday: {
          is_open: source.is_open,
          intervals: clonedIntervals.map((iv) => ({ ...iv })),
        },
      };
    });
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setValidationError(null);
    setSaveSuccess(null);
    onClearErrors();

    const parsedDuration = Number(defaultDuration);
    const localIssue = validateBookingSettingsDraft({
      timezone: timezone.trim(),
      defaultDurationMinutes: parsedDuration,
      operatingHours,
    });
    if (localIssue) {
      setValidationError(localIssue);
      return;
    }

    const payload: BusinessBookingSettingsUpdatePayload = {
      timezone: timezone.trim(),
      default_appointment_duration_minutes: parsedDuration,
      operating_hours: operatingHours,
    };

    try {
      await onUpdateSettings(payload);
      setSaveSuccess("Booking settings updated successfully.");
    } catch {
      // Server validation error surfaced via saveError
    }
  };

  return (
    <>
      {saveSuccess && (
        <div
          role="status"
          className="flex items-center justify-between gap-2 p-3 rounded-xl bg-status-success/10 border border-status-success/20 text-status-success text-xs"
        >
          <div className="flex items-center gap-2">
            <CheckCircleIcon className="w-4 h-4 shrink-0" />
            <span className="font-medium">{saveSuccess}</span>
          </div>
          <button
            type="button"
            onClick={() => setSaveSuccess(null)}
            aria-label="Dismiss save confirmation"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {(validationError || saveError) && (
        <div
          role="alert"
          className="flex items-start gap-2.5 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
        >
          <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
          <span className="font-medium">{validationError || saveError}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-6">
        <Card className="p-6 space-y-4">
          <div className="border-b border-border-soft pb-3">
            <h2 className="text-sm font-semibold text-main-text">
              Timezone & Default Duration
            </h2>
            <p className="text-xs text-secondary-text mt-0.5">
              Availability lookups and chat booking summaries use this timezone
              and slot duration.
            </p>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-xs">
            <div>
              <label
                htmlFor="booking-timezone-input"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Business Timezone (IANA) <span className="text-cherry">*</span>
              </label>
              <input
                id="booking-timezone-input"
                type="text"
                list="booking-iana-timezones"
                value={timezone}
                onChange={(e) => {
                  setTimezone(e.target.value);
                  setValidationError(null);
                  setSaveSuccess(null);
                }}
                placeholder="e.g. Asia/Karachi"
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
              <datalist id="booking-iana-timezones">
                {availableTimezones.map((tz) => (
                  <option key={tz} value={tz} />
                ))}
              </datalist>
              <div className="flex flex-wrap gap-1.5 mt-2">
                {COMMON_TIMEZONE_PRESETS.slice(0, 4).map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => {
                      setTimezone(preset);
                      setValidationError(null);
                      setSaveSuccess(null);
                    }}
                    className={`px-2 py-0.5 rounded border text-[11px] transition ${
                      timezone === preset
                        ? "bg-cherry text-white border-cherry"
                        : "bg-warm-ivory border-border-main text-secondary-text hover:text-main-text"
                    }`}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </div>

            <div>
              <label
                htmlFor="booking-default-duration"
                className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
              >
                Default Appointment Duration (Minutes) *
              </label>
              <input
                id="booking-default-duration"
                type="number"
                min={1}
                step={1}
                value={defaultDuration}
                onChange={(e) => {
                  setDefaultDuration(e.target.value);
                  setValidationError(null);
                  setSaveSuccess(null);
                }}
                className="w-full px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
              <p className="text-[11px] text-muted-text mt-1">
                Used when customers or owners do not specify a custom duration.
              </p>
            </div>
          </div>
        </Card>

        <Card className="p-6 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 border-b border-border-soft pb-3">
            <div>
              <h2 className="text-sm font-semibold text-main-text">
                Weekly Operating Hours
              </h2>
              <p className="text-xs text-secondary-text mt-0.5">
                Open days require at least one non-overlapping interval (e.g.
                09:00–13:00, 14:00–18:00).
              </p>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={handleCopyMondayToWeekdays}
            >
              Copy Monday to Tue–Fri
            </Button>
          </div>

          <div className="divide-y divide-border-soft">
            {WEEKDAY_KEYS.map((day) => {
              const schedule = operatingHours[day];
              return (
                <div
                  key={day}
                  data-testid={`operating-hours-${day}`}
                  className="py-3.5 flex flex-col md:flex-row md:items-start md:justify-between gap-3 text-xs"
                >
                  <div className="flex items-center gap-3 min-w-[160px]">
                    <input
                      id={`day-open-${day}`}
                      type="checkbox"
                      checked={schedule.is_open}
                      onChange={() => handleToggleDay(day)}
                      className="w-4 h-4 accent-cherry rounded border-border-main"
                    />
                    <label
                      htmlFor={`day-open-${day}`}
                      className="font-semibold text-main-text cursor-pointer"
                    >
                      {WEEKDAY_LABELS[day]}
                    </label>
                    <Badge
                      variant={schedule.is_open ? "success" : "outline"}
                      className="text-[10px]"
                    >
                      {schedule.is_open ? "Open" : "Closed"}
                    </Badge>
                  </div>

                  <div className="flex-1 space-y-2">
                    {!schedule.is_open ? (
                      <p className="text-muted-text italic py-1">
                        Closed all day
                      </p>
                    ) : (
                      <>
                        {schedule.intervals.map((iv, idx) => (
                          <div
                            key={`${day}-iv-${idx}`}
                            className="flex flex-wrap items-center gap-2"
                          >
                            <label
                              className="sr-only"
                              htmlFor={`${day}-open-${idx}`}
                            >
                              {WEEKDAY_LABELS[day]} interval {idx + 1} open time
                            </label>
                            <input
                              id={`${day}-open-${idx}`}
                              type="time"
                              value={iv.open}
                              onChange={(e) =>
                                handleIntervalChange(
                                  day,
                                  idx,
                                  "open",
                                  e.target.value
                                )
                              }
                              className="px-2.5 py-1.5 rounded-lg border border-border-main bg-white text-main-text"
                            />
                            <span className="text-secondary-text">to</span>
                            <label
                              className="sr-only"
                              htmlFor={`${day}-close-${idx}`}
                            >
                              {WEEKDAY_LABELS[day]} interval {idx + 1} close
                              time
                            </label>
                            <input
                              id={`${day}-close-${idx}`}
                              type="time"
                              value={iv.close}
                              onChange={(e) =>
                                handleIntervalChange(
                                  day,
                                  idx,
                                  "close",
                                  e.target.value
                                )
                              }
                              className="px-2.5 py-1.5 rounded-lg border border-border-main bg-white text-main-text"
                            />
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={() => handleRemoveInterval(day, idx)}
                              aria-label={`Remove ${WEEKDAY_LABELS[day]} interval ${idx + 1}`}
                              className="text-status-error hover:bg-status-error/10"
                            >
                              <TrashIcon className="w-3.5 h-3.5" />
                            </Button>
                          </div>
                        ))}
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => handleAddInterval(day)}
                        >
                          <PlusIcon className="w-3 h-3 mr-1" />
                          Add Interval
                        </Button>
                      </>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </Card>

        <div className="flex items-center justify-end gap-3">
          <Button
            type="button"
            variant="outline"
            size="md"
            disabled={isSaving}
            onClick={() => {
              if (initialSettings) {
                setTimezone(initialSettings.timezone);
                setDefaultDuration(
                  String(initialSettings.default_appointment_duration_minutes)
                );
                setOperatingHours(
                  cloneOperatingHours(initialSettings.operating_hours)
                );
              }
              setValidationError(null);
              setSaveSuccess(null);
              onClearErrors();
            }}
          >
            Reset Changes
          </Button>
          <Button type="submit" variant="primary" size="md" disabled={isSaving}>
            {isSaving ? "Saving Settings…" : "Save Booking Settings"}
          </Button>
        </div>
      </form>
    </>
  );
}

/**
 * Owner Booking Settings page view for IANA timezone, 7-day operating hours
 * (with multiple intervals per day), and default appointment duration.
 */
export function BookingSettingsView({
  businessId,
  businessName,
  store,
  calendarStore,
  autoFetch = true,
  calendarCallbackNotice = null,
  onDismissCalendarCallbackNotice,
}: BookingSettingsViewProps) {
  const {
    settings,
    isLoading,
    isSaving,
    error: loadError,
    saveError,
    refetch,
    updateSettings,
    clearErrors,
  } = useBookingSettings({
    businessId,
    store,
    enabled: autoFetch,
  });

  if (isLoading && !settings) {
    return (
      <div
        aria-busy="true"
        aria-label="Loading booking settings"
        className="space-y-4 animate-pulse"
      >
        <div className="h-16 rounded-xl bg-white border border-border-main" />
        <div className="h-40 rounded-xl bg-white border border-border-main" />
        <div className="h-80 rounded-xl bg-white border border-border-main" />
      </div>
    );
  }

  if (loadError && !settings) {
    return (
      <Card className="p-8 text-center">
        <div
          role="alert"
          className="max-w-md mx-auto flex flex-col items-center gap-3"
        >
          <div className="w-11 h-11 rounded-xl bg-status-error/10 text-status-error border border-status-error/20 flex items-center justify-center">
            <AlertCircleIcon className="w-5 h-5" />
          </div>
          <div>
            <h2 className="text-sm font-semibold text-main-text">
              Unable to load booking settings
            </h2>
            <p className="text-xs text-secondary-text mt-1">{loadError}</p>
          </div>
          <Button
            type="button"
            variant="primary"
            size="sm"
            onClick={() => void refetch()}
          >
            Retry
          </Button>
        </div>
      </Card>
    );
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-4 border-b border-border-main">
        <div>
          <div className="flex items-center gap-2.5 flex-wrap">
            <h1 className="text-xl font-bold text-main-text tracking-tight flex items-center gap-2">
              <SettingsIcon className="w-5 h-5 text-cherry" />
              <span>Booking Settings</span>
            </h1>
            {businessName && (
              <Badge variant="cherry" className="text-[11px]">
                {businessName}
              </Badge>
            )}
          </div>
          <p className="text-xs text-secondary-text mt-1">
            Configure your business IANA timezone, 7-day operating hours, and
            default slot duration.
          </p>
        </div>

        <Link
          href="/appointments"
          id="link-back-appointments"
          className="inline-flex items-center justify-center px-3 py-1.5 text-xs font-medium rounded-md border border-border-main hover:border-cherry/50 text-main-text hover:bg-cherry-soft transition w-fit"
        >
          <AppointmentsIcon className="w-3.5 h-3.5 mr-1.5" />
          Back to Appointments
        </Link>
      </div>

      <BookingSettingsForm
        key={`${settings?.business_id ?? "none"}:${settings?.updated_at ?? "init"}`}
        initialSettings={settings}
        isSaving={isSaving}
        saveError={saveError}
        onUpdateSettings={updateSettings}
        onClearErrors={clearErrors}
      />

      <GoogleCalendarSettingsCard
        businessId={businessId}
        store={calendarStore}
        autoFetch={autoFetch}
        callbackNotice={calendarCallbackNotice}
        onDismissCallbackNotice={onDismissCalendarCallbackNotice}
      />
    </div>
  );
}
