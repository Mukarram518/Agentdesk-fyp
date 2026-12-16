"use client";

import React from "react";
import Link from "next/link";
import { Card, CardHeader, CardTitle } from "@/components/ui/Card";
import { Badge } from "@/components/ui/Badge";
import { getButtonClasses } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { AppointmentsIcon } from "@/components/ui/icons";
import {
  formatAppointmentDateTime,
  getAppointmentStatusMeta,
  resolveSafeTimeZone,
} from "@/components/appointments/appointment-formatters";
import { detectTextDirection } from "@/lib/chat/text-direction";
import type { DashboardAppointmentItem } from "@/types/dashboard";

export interface UpcomingAppointmentsCardProps {
  appointments: DashboardAppointmentItem[];
  upcomingCount: number;
  timezone?: string | null;
  isLoading: boolean;
}

export function UpcomingAppointmentsCard({
  appointments,
  upcomingCount,
  timezone,
  isLoading,
}: UpcomingAppointmentsCardProps) {
  const safeTimezone = resolveSafeTimeZone(timezone);

  return (
    <Card className="flex flex-col" data-testid="upcoming-appointments-card">
      <CardHeader>
        <div className="flex items-center gap-2">
          <AppointmentsIcon className="w-4 h-4 text-cherry" />
          <CardTitle>Upcoming appointments</CardTitle>
        </div>
        <Badge variant="outline">{upcomingCount} Upcoming</Badge>
      </CardHeader>

      {isLoading && appointments.length === 0 ? (
        <div className="space-y-2.5 animate-pulse flex-1" aria-busy="true">
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
          <div className="h-16 rounded-lg bg-warm-ivory border border-border-soft" />
        </div>
      ) : appointments.length > 0 ? (
        <div className="flex-1 flex flex-col justify-between gap-3">
          <div className="space-y-2.5">
            {appointments.slice(0, 4).map((appt) => {
              const statusMeta = getAppointmentStatusMeta(appt.status);
              const nameDir = detectTextDirection(appt.customer_name);

              return (
                <Link
                  key={appt.id}
                  href="/appointments"
                  className="block p-3 rounded-lg border border-border-soft bg-warm-ivory/60 hover:border-cherry/40 hover:bg-white transition text-xs"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p
                        dir={nameDir}
                        className="font-medium text-main-text truncate"
                      >
                        {appt.customer_name}
                      </p>
                      <p className="text-[11px] text-secondary-text truncate mt-0.5">
                        {formatAppointmentDateTime(
                          appt.scheduled_at,
                          safeTimezone
                        )}
                      </p>
                    </div>
                    <Badge variant={statusMeta.variant} className="shrink-0">
                      {statusMeta.label}
                    </Badge>
                  </div>
                  {(appt.service || appt.duration_minutes) && (
                    <p className="text-[11px] text-muted-text mt-1 truncate">
                      {appt.service ? `${appt.service} · ` : ""}
                      {appt.duration_minutes} min
                    </p>
                  )}
                </Link>
              );
            })}
          </div>

          <div className="flex items-center justify-between gap-2 pt-2 border-t border-border-soft">
            <Link
              href="/appointments/settings"
              className={getButtonClasses({ variant: "outline", size: "sm" })}
            >
              Booking Hours
            </Link>
            <Link
              href="/appointments"
              className={getButtonClasses({ variant: "primary", size: "sm" })}
            >
              View Appointments
            </Link>
          </div>
        </div>
      ) : (
        <div className="flex-1 flex flex-col justify-center">
          <EmptyState
            icon={<AppointmentsIcon className="w-6 h-6" />}
            title="No upcoming bookings"
            description="Future confirmed, pending, and rescheduled appointments coordinated by your AI agent will appear here."
          />
          <div className="mt-3 flex justify-center">
            <Link
              href="/appointments/settings"
              className={getButtonClasses({ variant: "outline", size: "sm" })}
            >
              Configure booking hours →
            </Link>
          </div>
        </div>
      )}
    </Card>
  );
}
