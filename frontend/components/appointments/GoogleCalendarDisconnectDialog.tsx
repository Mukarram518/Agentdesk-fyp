"use client";

import React, { useEffect } from "react";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon, CloseIcon } from "@/components/ui/icons";

export interface GoogleCalendarDisconnectDialogProps {
  accountEmail: string | null;
  selectedCalendarName: string | null;
  isOpen: boolean;
  isDisconnecting: boolean;
  error: string | null;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

/**
 * Confirmation modal shown before disconnecting Google Calendar from a business.
 * Explains that future synchronization stops while local appointments and historical
 * Google Calendar events are preserved.
 */
export function GoogleCalendarDisconnectDialog({
  accountEmail,
  selectedCalendarName,
  isOpen,
  isDisconnecting,
  error,
  onConfirm,
  onCancel,
}: GoogleCalendarDisconnectDialogProps) {
  useEffect(() => {
    if (!isOpen) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !isDisconnecting) {
        onCancel();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [isOpen, isDisconnecting, onCancel]);

  if (!isOpen) {
    return null;
  }

  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-black/40 backdrop-blur-[1px]"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="gcal-disconnect-dialog-title"
      aria-describedby="gcal-disconnect-dialog-description"
      data-testid="gcal-disconnect-dialog"
    >
      <div className="w-full max-w-md rounded-2xl bg-white border border-border-main shadow-2xl overflow-hidden">
        <header className="px-5 py-4 border-b border-border-main bg-warm-ivory flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2
              id="gcal-disconnect-dialog-title"
              className="text-sm font-semibold text-main-text"
            >
              Disconnect Google Calendar
            </h2>
            <p className="text-[11px] text-secondary-text">
              Stop syncing future appointments with Google Calendar.
            </p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={isDisconnecting}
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
              data-testid="gcal-disconnect-dialog-error"
              className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
            >
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <p
            id="gcal-disconnect-dialog-description"
            className="text-xs text-secondary-text leading-relaxed"
          >
            Disconnecting stops future Google Calendar synchronization. Your
            existing local appointments and historical Google Calendar events
            will <strong>not</strong> be deleted.
          </p>

          {(accountEmail || selectedCalendarName) && (
            <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2 text-xs">
              {accountEmail && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-secondary-text">Google Account</span>
                  <span className="font-semibold text-main-text truncate">
                    {accountEmail}
                  </span>
                </div>
              )}
              {selectedCalendarName && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-secondary-text">Selected Calendar</span>
                  <span className="font-medium text-main-text truncate">
                    {selectedCalendarName}
                  </span>
                </div>
              )}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isDisconnecting}
              onClick={onCancel}
              data-testid="gcal-disconnect-cancel"
            >
              Go Back
            </Button>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={isDisconnecting}
              onClick={() => void onConfirm()}
              data-testid="gcal-disconnect-confirm"
            >
              {isDisconnecting ? "Disconnecting…" : "Confirm Disconnect"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
