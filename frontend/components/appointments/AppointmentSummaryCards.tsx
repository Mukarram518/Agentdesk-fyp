import React from "react";
import { Card } from "@/components/ui/Card";
import {
  AppointmentsIcon,
  CheckCircleIcon,
  AlertCircleIcon,
} from "@/components/ui/icons";
import type { Appointment } from "@/types/appointments";
import { countAppointmentsByStatus } from "./appointment-formatters";

export interface AppointmentSummaryCardsProps {
  appointments: Appointment[];
  total: number;
  businessTimezone: string;
  hasActiveFilters: boolean;
  isLoading: boolean;
}

/**
 * Displays appointment status breakdown and server-reported matching total.
 */
export function AppointmentSummaryCards({
  appointments,
  total,
  businessTimezone,
  hasActiveFilters,
  isLoading,
}: AppointmentSummaryCardsProps) {
  const counts = countAppointmentsByStatus(appointments);

  return (
    <section
      aria-label="Appointment summary"
      className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3"
    >
      <Card className="p-4 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">
            {hasActiveFilters ? "Matching Total" : "Total Appointments"}
          </p>
          <p
            data-testid="appointments-total-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {isLoading && total === 0 ? "…" : total}
          </p>
          <p className="text-[11px] text-muted-text mt-1 truncate">
            TZ: {businessTimezone}
          </p>
        </div>
        <div className="w-9 h-9 rounded-xl bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center shrink-0">
          <AppointmentsIcon className="w-4 h-4" />
        </div>
      </Card>

      <Card className="p-4 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">Confirmed</p>
          <p
            data-testid="appointments-confirmed-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {counts.confirmed}
          </p>
          <p className="text-[11px] text-muted-text mt-1">In current view</p>
        </div>
        <div className="w-9 h-9 rounded-xl bg-status-success/10 text-status-success border border-status-success/20 flex items-center justify-center shrink-0">
          <CheckCircleIcon className="w-4 h-4" />
        </div>
      </Card>

      <Card className="p-4 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">Pending</p>
          <p
            data-testid="appointments-pending-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {counts.pending}
          </p>
          <p className="text-[11px] text-muted-text mt-1">Awaiting confirm</p>
        </div>
        <div className="w-9 h-9 rounded-xl bg-status-warning/10 text-status-warning border border-status-warning/20 flex items-center justify-center shrink-0">
          <AlertCircleIcon className="w-4 h-4" />
        </div>
      </Card>

      <Card className="p-4 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">Rescheduled</p>
          <p
            data-testid="appointments-rescheduled-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {counts.rescheduled}
          </p>
          <p className="text-[11px] text-muted-text mt-1">Moved once</p>
        </div>
        <div className="w-9 h-9 rounded-xl bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center shrink-0 text-xs font-bold">
          R
        </div>
      </Card>

      <Card className="p-4 flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-medium text-secondary-text">
            Done / Cancelled
          </p>
          <p
            data-testid="appointments-terminal-count"
            className="text-2xl font-bold tracking-tight text-main-text mt-1 tabular-nums"
          >
            {counts.completed + counts.cancelled}
          </p>
          <p className="text-[11px] text-muted-text mt-1">
            {counts.completed} done · {counts.cancelled} cancelled
          </p>
        </div>
        <div className="w-9 h-9 rounded-xl bg-warm-ivory text-secondary-text border border-border-main flex items-center justify-center shrink-0 text-xs font-bold">
          ✓
        </div>
      </Card>
    </section>
  );
}
