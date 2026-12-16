"use client";

import React, { useMemo, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { AlertCircleIcon, AppointmentsIcon } from "@/components/ui/icons";
import type {
  Appointment,
  AppointmentAvailabilityResponse,
} from "@/types/appointments";
import {
  formatAppointmentTime,
  formatNullableAppointmentText,
  getAppointmentStatusMeta,
  getDateKeyInTimezone,
} from "./appointment-formatters";

export interface AppointmentCalendarViewProps {
  appointments: Appointment[];
  selectedDate: string;
  businessTimezone: string;
  availability: AppointmentAvailabilityResponse | null;
  isAvailabilityLoading: boolean;
  availabilityError: string | null;
  onSelectDate: (dateYmd: string) => void;
  onRetryAvailability: () => void;
  onSelectAppointment: (appointment: Appointment) => void;
  onBookSlot: (slotStartIso: string) => void;
}

function parseYmdParts(ymd: string): { year: number; month: number; day: number } {
  const match = ymd.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!match) {
    const now = new Date();
    return {
      year: now.getUTCFullYear(),
      month: now.getUTCMonth() + 1,
      day: now.getUTCDate(),
    };
  }
  return {
    year: Number(match[1]),
    month: Number(match[2]),
    day: Number(match[3]),
  };
}

function buildMonthGrid(year: number, month1To12: number): Array<string | null> {
  const firstDay = new Date(Date.UTC(year, month1To12 - 1, 1));
  const daysInMonth = new Date(Date.UTC(year, month1To12, 0)).getUTCDate();
  // Monday-first grid (0 = Mon ... 6 = Sun)
  const mondayBasedOffset = (firstDay.getUTCDay() + 6) % 7;

  const cells: Array<string | null> = [];
  for (let i = 0; i < mondayBasedOffset; i += 1) {
    cells.push(null);
  }
  for (let day = 1; day <= daysInMonth; day += 1) {
    cells.push(
      `${String(year).padStart(4, "0")}-${String(month1To12).padStart(2, "0")}-${String(day).padStart(2, "0")}`
    );
  }
  while (cells.length % 7 !== 0) {
    cells.push(null);
  }
  return cells;
}

function shiftMonth(year: number, month1To12: number, delta: number): {
  year: number;
  month: number;
} {
  const d = new Date(Date.UTC(year, month1To12 - 1 + delta, 1));
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1 };
}

/**
 * Date-based Calendar & Daily Schedule view combining appointments in business timezone
 * with live available booking slots from `/api/v1/appointments/availability`.
 */
export function AppointmentCalendarView({
  appointments,
  selectedDate,
  businessTimezone,
  availability,
  isAvailabilityLoading,
  availabilityError,
  onSelectDate,
  onRetryAvailability,
  onSelectAppointment,
  onBookSlot,
}: AppointmentCalendarViewProps) {
  const selectedParts = parseYmdParts(selectedDate);
  const [visibleMonth, setVisibleMonth] = useState<{
    year: number;
    month: number;
  }>(() => ({ year: selectedParts.year, month: selectedParts.month }));

  const appointmentsByDate = useMemo(() => {
    const grouped = new Map<string, Appointment[]>();
    for (const appt of appointments) {
      const dateKey = getDateKeyInTimezone(appt.scheduled_at, businessTimezone);
      if (!dateKey) {
        continue;
      }
      const list = grouped.get(dateKey) ?? [];
      list.push(appt);
      grouped.set(dateKey, list);
    }
    for (const [k, list] of grouped.entries()) {
      list.sort(
        (a, b) =>
          new Date(a.scheduled_at).getTime() - new Date(b.scheduled_at).getTime()
      );
      grouped.set(k, list);
    }
    return grouped;
  }, [appointments, businessTimezone]);

  const monthCells = useMemo(
    () => buildMonthGrid(visibleMonth.year, visibleMonth.month),
    [visibleMonth.year, visibleMonth.month]
  );

  const monthTitle = useMemo(() => {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: "UTC",
      month: "long",
      year: "numeric",
    }).format(new Date(Date.UTC(visibleMonth.year, visibleMonth.month - 1, 1)));
  }, [visibleMonth.year, visibleMonth.month]);

  const selectedDayAppointments = appointmentsByDate.get(selectedDate) ?? [];

  const handleMonthStep = (delta: number) => {
    setVisibleMonth((prev) => shiftMonth(prev.year, prev.month, delta));
  };

  const handleDateInputChange = (nextDate: string) => {
    if (!nextDate) {
      return;
    }
    const parts = parseYmdParts(nextDate);
    setVisibleMonth({ year: parts.year, month: parts.month });
    onSelectDate(nextDate);
  };

  return (
    <div
      data-testid="appointment-calendar-view"
      className="grid grid-cols-1 lg:grid-cols-12 gap-5"
    >
      {/* Left: Month Grid Calendar */}
      <Card className="lg:col-span-5 p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-sm font-semibold text-main-text">
              {monthTitle}
            </h3>
            <p className="text-[11px] text-secondary-text">
              Business timezone: {businessTimezone}
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => handleMonthStep(-1)}
              aria-label="Previous month"
            >
              Prev
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => handleMonthStep(1)}
              aria-label="Next month"
            >
              Next
            </Button>
          </div>
        </div>

        <div>
          <label
            htmlFor="calendar-jump-date"
            className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text mb-1"
          >
            Jump to Date
          </label>
          <input
            id="calendar-jump-date"
            type="date"
            value={selectedDate}
            onChange={(e) => handleDateInputChange(e.target.value)}
            className="w-full px-3 py-1.5 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
          />
        </div>

        <div className="grid grid-cols-7 gap-1 text-center">
          {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((wd) => (
            <div
              key={wd}
              className="py-1 text-[10px] font-semibold uppercase tracking-wider text-muted-text"
            >
              {wd}
            </div>
          ))}
          {monthCells.map((cellDate, idx) => {
            if (!cellDate) {
              return <div key={`empty-${idx}`} className="h-11 rounded-lg" />;
            }
            const dayNum = Number(cellDate.slice(-2));
            const dayBookings = appointmentsByDate.get(cellDate) ?? [];
            const isSelected = cellDate === selectedDate;
            return (
              <button
                key={cellDate}
                type="button"
                onClick={() => onSelectDate(cellDate)}
                aria-pressed={isSelected}
                aria-label={`${cellDate}, ${dayBookings.length} appointments`}
                className={`h-11 rounded-lg border text-xs flex flex-col items-center justify-center transition ${
                  isSelected
                    ? "bg-cherry text-white border-cherry font-semibold shadow-xs"
                    : dayBookings.length > 0
                      ? "bg-cherry-soft/60 border-cherry/30 text-main-text hover:bg-cherry-soft"
                      : "bg-warm-ivory/60 border-border-soft text-secondary-text hover:bg-warm-ivory"
                }`}
              >
                <span>{dayNum}</span>
                {dayBookings.length > 0 && (
                  <span
                    className={`text-[9px] leading-none mt-0.5 ${
                      isSelected ? "text-white/90" : "text-cherry font-semibold"
                    }`}
                  >
                    {dayBookings.length}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </Card>

      {/* Right: Selected Day Schedule & Live Available Slots */}
      <div className="lg:col-span-7 space-y-5">
        <Card className="p-5 space-y-3">
          <CardHeader className="mb-1 pb-2">
            <div className="flex items-center gap-2">
              <AppointmentsIcon className="w-4 h-4 text-cherry" />
              <CardTitle>Schedule for {selectedDate}</CardTitle>
            </div>
            <Badge variant="outline">
              {selectedDayAppointments.length} booked
            </Badge>
          </CardHeader>

          {selectedDayAppointments.length === 0 ? (
            <p className="text-xs text-secondary-text py-3">
              No loaded appointments fall on {selectedDate}. Select another date
              or choose an available slot below to book one.
            </p>
          ) : (
            <div className="space-y-2">
              {selectedDayAppointments.map((appt) => {
                const statusMeta = getAppointmentStatusMeta(appt.status);
                return (
                  <div
                    key={appt.id}
                    className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 p-3 rounded-lg border border-border-main bg-warm-ivory/40"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-semibold text-main-text">
                          {formatAppointmentTime(
                            appt.scheduled_at,
                            businessTimezone
                          )}
                        </span>
                        <span className="text-[11px] text-muted-text">
                          ({appt.duration_minutes} min)
                        </span>
                        <Badge variant={statusMeta.variant}>
                          {statusMeta.label}
                        </Badge>
                      </div>
                      <p className="text-xs font-medium text-main-text">
                        <span dir="auto">{appt.customer_name}</span> ·{" "}
                        <span dir="auto" className="text-secondary-text font-normal">
                          {formatNullableAppointmentText(
                            appt.service,
                            "General"
                          )}
                        </span>
                      </p>
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => onSelectAppointment(appt)}
                    >
                      Inspect
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </Card>

        <Card className="p-5 space-y-3">
          <CardHeader className="mb-1 pb-2">
            <div>
              <CardTitle>Available Slots ({selectedDate})</CardTitle>
              <p className="text-[11px] text-secondary-text mt-0.5">
                Computed from business operating hours and active bookings
              </p>
            </div>
            {availability && (
              <Badge variant={availability.is_open ? "success" : "outline"}>
                {availability.is_open
                  ? `${availability.slots.length} open slots`
                  : "Closed"}
              </Badge>
            )}
          </CardHeader>

          {isAvailabilityLoading && (
            <div
              aria-busy="true"
              className="grid grid-cols-2 sm:grid-cols-3 gap-2 animate-pulse"
            >
              {[1, 2, 3, 4, 5, 6].map((idx) => (
                <div
                  key={idx}
                  className="h-9 rounded-lg bg-warm-ivory border border-border-soft"
                />
              ))}
            </div>
          )}

          {!isAvailabilityLoading && availabilityError && (
            <div
              role="alert"
              className="flex items-center justify-between gap-2 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
            >
              <div className="flex items-center gap-2">
                <AlertCircleIcon className="w-4 h-4 shrink-0" />
                <span>{availabilityError}</span>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={onRetryAvailability}
              >
                Retry
              </Button>
            </div>
          )}

          {!isAvailabilityLoading &&
            !availabilityError &&
            availability &&
            !availability.is_open && (
              <p className="text-xs text-secondary-text py-2">
                This business is closed on {selectedDate}. Update weekday hours
                in Booking Settings if needed.
              </p>
            )}

          {!isAvailabilityLoading &&
            !availabilityError &&
            availability &&
            availability.is_open &&
            availability.slots.length === 0 && (
              <p className="text-xs text-secondary-text py-2">
                No remaining open {availability.duration_minutes}-minute slots on{" "}
                {selectedDate}.
              </p>
            )}

          {!isAvailabilityLoading &&
            !availabilityError &&
            availability &&
            availability.slots.length > 0 && (
              <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 gap-2">
                {availability.slots.map((slot) => (
                  <button
                    key={slot.start_at}
                    type="button"
                    onClick={() => onBookSlot(slot.start_at)}
                    className="px-2.5 py-2 rounded-lg border border-border-main bg-white hover:border-cherry hover:bg-cherry-soft text-xs font-medium text-main-text transition text-center"
                  >
                    {formatAppointmentTime(
                      slot.start_at,
                      availability.timezone || businessTimezone
                    )}
                  </button>
                ))}
              </div>
            )}
        </Card>
      </div>
    </div>
  );
}
