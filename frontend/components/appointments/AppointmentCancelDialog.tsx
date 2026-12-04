"use client";

import React, { useEffect } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon, CloseIcon } from "@/components/ui/icons";
import type { Appointment } from "@/types/appointments";
import {
  formatAppointmentDateTime,
  formatNullableAppointmentText,
  getAppointmentStatusMeta,
} from "./appointment-formatters";

export interface AppointmentCancelDialogProps {
  appointment: Appointment | null;
  businessTimezone: string;
  isOpen: boolean;
  isSubmitting: boolean;
  error: string | null;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

/**
 * Explicit confirmation dialog shown before cancelling an appointment.
 * Keeps error state visible inside the dialog if the API request fails.
 */
export function AppointmentCancelDialog({
  appointment,
  businessTimezone,
  isOpen,
  isSubmitting,
  error,
  onConfirm,
  onCancel,
}: AppointmentCancelDialogProps) {
  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isSubmitting) {
        onCancel();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, isSubmitting, onCancel]);

  if (!isOpen || !appointment) {
    return null;
  }

  const statusMeta = getAppointmentStatusMeta(appointment.status);

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-black/40 backdrop-blur-[1px]"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="appointment-cancel-dialog-title"
      aria-describedby="appointment-cancel-dialog-description"
      data-testid="appointment-cancel-dialog"
    >
      <div className="w-full max-w-md rounded-2xl bg-white border border-border-main shadow-2xl overflow-hidden">
        <header className="px-5 py-4 border-b border-border-main bg-warm-ivory flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2
              id="appointment-cancel-dialog-title"
              className="text-sm font-semibold text-main-text"
            >
              Confirm Appointment Cancellation
            </h2>
            <p className="text-[11px] text-secondary-text">
              This action frees the time slot and cannot be undone.
            </p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={isSubmitting}
            onClick={onCancel}
            aria-label="Go Back"
          >
            <CloseIcon className="w-4 h-4" />
          </Button>
        </header>

        <div className="p-5 space-y-4">
          {error && (
            <div
              role="alert"
              data-testid="cancel-dialog-error"
              className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
            >
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <p
            id="appointment-cancel-dialog-description"
            className="text-xs text-secondary-text leading-relaxed"
          >
            Are you sure you want to cancel this appointment? Its status will
            change to <strong>Cancelled</strong> immediately.
          </p>

          <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Customer</span>
              <span dir="auto" className="font-semibold text-main-text">
                {appointment.customer_name}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Scheduled</span>
              <span className="font-medium text-main-text text-right">
                {formatAppointmentDateTime(
                  appointment.scheduled_at,
                  businessTimezone
                )}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Service</span>
              <span dir="auto" className="text-main-text">
                {formatNullableAppointmentText(appointment.service, "General")}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-secondary-text">Current Status</span>
              <Badge variant={statusMeta.variant}>{statusMeta.label}</Badge>
            </div>
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isSubmitting}
              onClick={onCancel}
              data-testid="cancel-dialog-go-back"
            >
              Go Back
            </Button>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={isSubmitting}
              onClick={() => void onConfirm()}
              data-testid="cancel-dialog-confirm"
            >
              {isSubmitting ? "Cancelling…" : "Confirm"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
