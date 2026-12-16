"use client";

import React from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { AlertCircleIcon, AppointmentsIcon } from "@/components/ui/icons";
import {
  canCancelAppointment,
  canCompleteAppointment,
  canConfirmAppointment,
  type Appointment,
  type AppointmentStatus,
} from "@/types/appointments";
import {
  formatAppointmentDateTime,
  formatNullableAppointmentText,
  getAppointmentStatusMeta,
} from "./appointment-formatters";

export interface AppointmentTableProps {
  appointments: Appointment[];
  businessTimezone: string;
  isLoading: boolean;
  error: string | null;
  hasActiveFilters: boolean;
  mutatingAppointmentId: string | null;
  onRetry: () => void;
  onResetFilters: () => void;
  onSelectAppointment: (appointment: Appointment) => void;
  onStatusAction: (appointmentId: string, nextStatus: AppointmentStatus) => void;
  onCancelAction: (appointmentId: string) => void;
  onCreateClick?: () => void;
}

function AppointmentLoadingSkeleton() {
  return (
    <div
      aria-busy="true"
      aria-label="Loading appointments"
      className="space-y-3 animate-pulse"
    >
      <div className="hidden md:block rounded-xl border border-border-main bg-white overflow-hidden">
        <div className="h-10 bg-warm-ivory border-b border-border-main" />
        {[1, 2, 3, 4].map((row) => (
          <div
            key={row}
            className="flex items-center justify-between gap-4 px-5 py-4 border-b border-border-soft last:border-b-0"
          >
            <div className="h-4 w-32 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-4 w-36 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-4 w-28 rounded bg-warm-ivory border border-border-soft" />
            <div className="h-5 w-20 rounded-full bg-warm-ivory border border-border-soft" />
            <div className="h-8 w-36 rounded-lg bg-warm-ivory border border-border-soft" />
          </div>
        ))}
      </div>

      <div className="md:hidden space-y-3">
        {[1, 2, 3].map((card) => (
          <div
            key={card}
            className="rounded-xl border border-border-main bg-white p-4 space-y-3"
          >
            <div className="flex justify-between gap-2">
              <div className="h-4 w-32 rounded bg-warm-ivory" />
              <div className="h-5 w-20 rounded-full bg-warm-ivory" />
            </div>
            <div className="h-3.5 w-full rounded bg-warm-ivory" />
            <div className="h-8 w-full rounded-lg bg-warm-ivory" />
          </div>
        ))}
      </div>
    </div>
  );
}

function renderRowActions(
  appt: Appointment,
  isBusy: boolean,
  onSelect: (a: Appointment) => void,
  onStatusAction: (id: string, status: AppointmentStatus) => void,
  onCancelAction: (id: string) => void
) {
  const showConfirm = canConfirmAppointment(appt.status);
  const showComplete = canCompleteAppointment(appt.status);
  const showCancel = canCancelAppointment(appt.status);

  return (
    <div className="flex flex-wrap items-center justify-end gap-1.5">
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => onSelect(appt)}
      >
        Details
      </Button>
      {showConfirm && (
        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={isBusy}
          onClick={() => onStatusAction(appt.id, "confirmed")}
        >
          Confirm
        </Button>
      )}
      {showComplete && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={isBusy}
          onClick={() => onStatusAction(appt.id, "completed")}
        >
          Complete
        </Button>
      )}
      {showCancel && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={isBusy}
          onClick={() => onCancelAction(appt.id)}
          className="text-status-error hover:bg-status-error/10 hover:text-status-error"
        >
          Cancel
        </Button>
      )}
    </div>
  );
}

/**
 * Responsive Appointment Table + Mobile Cards supporting Option B actions and Urdu/RTL text.
 */
export function AppointmentTable({
  appointments,
  businessTimezone,
  isLoading,
  error,
  hasActiveFilters,
  mutatingAppointmentId,
  onRetry,
  onResetFilters,
  onSelectAppointment,
  onStatusAction,
  onCancelAction,
  onCreateClick,
}: AppointmentTableProps) {
  if (isLoading && appointments.length === 0) {
    return <AppointmentLoadingSkeleton />;
  }

  if (error && appointments.length === 0) {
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
            <h3 className="text-sm font-semibold text-main-text">
              Unable to load appointments
            </h3>
            <p className="text-xs text-secondary-text mt-1">{error}</p>
          </div>
          <Button type="button" variant="primary" size="sm" onClick={onRetry}>
            Retry
          </Button>
        </div>
      </Card>
    );
  }

  if (!isLoading && appointments.length === 0) {
    return (
      <Card className="p-4">
        <EmptyState
          icon={<AppointmentsIcon className="w-6 h-6" />}
          title={
            hasActiveFilters
              ? "No appointments match these filters"
              : "No appointments scheduled yet"
          }
          description={
            hasActiveFilters
              ? "Try clearing your status or date range filters to view all bookings."
              : "Create an appointment manually or let customers book via your Web Chat widget."
          }
          actionText={hasActiveFilters ? "Reset filters" : onCreateClick ? "Create Appointment" : undefined}
          onAction={hasActiveFilters ? onResetFilters : onCreateClick}
        />
      </Card>
    );
  }

  return (
    <div className="space-y-3">
      {/* Desktop Table */}
      <div className="hidden md:block rounded-xl border border-border-main bg-white shadow-xs overflow-x-auto">
        <table className="w-full text-left border-collapse">
          <thead>
            <tr className="bg-warm-ivory border-b border-border-main text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
              <th scope="col" className="py-3 px-4">Customer</th>
              <th scope="col" className="py-3 px-4">Contact</th>
              <th scope="col" className="py-3 px-4">Scheduled ({businessTimezone})</th>
              <th scope="col" className="py-3 px-4">Service</th>
              <th scope="col" className="py-3 px-4">Status</th>
              <th scope="col" className="py-3 px-4 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border-soft text-xs">
            {appointments.map((appt) => {
              const statusMeta = getAppointmentStatusMeta(appt.status);
              const isBusy = mutatingAppointmentId === appt.id;
              const contactText =
                appt.customer_phone || appt.customer_email || "Not provided";
              return (
                <tr
                  key={appt.id}
                  data-testid={`appointment-row-${appt.id}`}
                  className="hover:bg-warm-ivory/60 transition-colors"
                >
                  <td className="py-3.5 px-4 font-semibold text-main-text">
                    <div className="flex flex-col gap-0.5">
                      <span dir="auto">{appt.customer_name}</span>
                      <span className="text-[11px] font-normal text-muted-text">
                        {appt.conversation_id ? "Web Chat" : "Manual Entry"}
                      </span>
                    </div>
                  </td>
                  <td className="py-3.5 px-4 text-secondary-text">
                    <div className="space-y-0.5">
                      {appt.customer_phone && (
                        <p className="font-mono text-[11px] text-main-text">
                          {appt.customer_phone}
                        </p>
                      )}
                      {appt.customer_email && (
                        <p className="text-[11px] text-secondary-text">
                          {appt.customer_email}
                        </p>
                      )}
                      {!appt.customer_phone && !appt.customer_email && (
                        <p>{contactText}</p>
                      )}
                    </div>
                  </td>
                  <td className="py-3.5 px-4 text-main-text">
                    <p className="font-medium">
                      {formatAppointmentDateTime(
                        appt.scheduled_at,
                        businessTimezone
                      )}
                    </p>
                    <p className="text-[11px] text-muted-text">
                      {appt.duration_minutes} minutes
                    </p>
                  </td>
                  <td className="py-3.5 px-4 text-secondary-text max-w-[180px]">
                    <p dir="auto" className="truncate">
                      {formatNullableAppointmentText(appt.service, "General")}
                    </p>
                  </td>
                  <td className="py-3.5 px-4">
                    <Badge
                      variant={statusMeta.variant}
                      aria-label={statusMeta.srHint}
                    >
                      {statusMeta.label}
                    </Badge>
                  </td>
                  <td className="py-3.5 px-4 text-right">
                    {renderRowActions(
                      appt,
                      isBusy,
                      onSelectAppointment,
                      onStatusAction,
                      onCancelAction
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Mobile Cards */}
      <div className="md:hidden space-y-3">
        {appointments.map((appt) => {
          const statusMeta = getAppointmentStatusMeta(appt.status);
          const isBusy = mutatingAppointmentId === appt.id;
          return (
            <Card
              key={appt.id}
              data-testid={`appointment-card-${appt.id}`}
              className="p-4 space-y-3"
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <h3
                    dir="auto"
                    className="text-sm font-semibold text-main-text truncate"
                  >
                    {appt.customer_name}
                  </h3>
                  <p className="text-[11px] text-muted-text">
                    {appt.conversation_id ? "Web Chat" : "Manual Entry"}
                  </p>
                </div>
                <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
              </div>

              <div className="text-xs space-y-1 text-secondary-text">
                <p className="font-medium text-main-text">
                  {formatAppointmentDateTime(
                    appt.scheduled_at,
                    businessTimezone
                  )}{" "}
                  ({appt.duration_minutes}m)
                </p>
                <p dir="auto">
                  Service:{" "}
                  {formatNullableAppointmentText(appt.service, "General")}
                </p>
                {appt.customer_phone && <p>Phone: {appt.customer_phone}</p>}
                {appt.customer_email && <p>Email: {appt.customer_email}</p>}
              </div>

              <div className="pt-2 border-t border-border-soft">
                {renderRowActions(
                  appt,
                  isBusy,
                  onSelectAppointment,
                  onStatusAction,
                  onCancelAction
                )}
              </div>
            </Card>
          );
        })}
      </div>
    </div>
  );
}
