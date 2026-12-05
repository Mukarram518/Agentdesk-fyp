"use client";

import React, { useEffect, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  AppointmentsIcon,
  CheckCircleIcon,
  CloseIcon,
} from "@/components/ui/icons";
import type { GoogleCalendarStore } from "@/lib/appointments/google-calendar-store";
import { useGoogleCalendar } from "@/lib/appointments/use-google-calendar";
import {
  formatCalendarAccessRole,
  isWritableCalendarRole,
  mapGoogleCalendarCallbackReason,
} from "@/types/google-calendar";
import { GoogleCalendarDisconnectDialog } from "./GoogleCalendarDisconnectDialog";

export interface GoogleCalendarCallbackNotice {
  status: "connected" | "error";
  reason?: string | null;
}

export interface GoogleCalendarSettingsCardProps {
  businessId?: string | null;
  store?: GoogleCalendarStore;
  autoFetch?: boolean;
  callbackNotice?: GoogleCalendarCallbackNotice | null;
  onDismissCallbackNotice?: () => void;
  onRedirect?: (url: string) => void;
}

/**
 * Owner-only Google Calendar integration card embedded inside `/appointments/settings`.
 * Supports OAuth connect, calendar selection, status display, and confirmed disconnect
 * without storing tokens in frontend storage or state.
 */
export function GoogleCalendarSettingsCard({
  businessId,
  store,
  autoFetch = true,
  callbackNotice = null,
  onDismissCallbackNotice,
  onRedirect,
}: GoogleCalendarSettingsCardProps) {
  const {
    state,
    refetchStatus,
    loadCalendars,
    startConnect,
    selectCalendar,
    disconnect,
    clearFeedback,
  } = useGoogleCalendar({
    businessId,
    store,
    enabled: autoFetch,
  });

  const [userSelectedId, setUserSelectedId] = useState<string | null>(null);
  const [isDisconnectOpen, setIsDisconnectOpen] = useState(false);

  const status = state.status;
  const connected = Boolean(status?.connected);

  // Trigger a fresh status + calendar fetch immediately after OAuth callback success
  useEffect(() => {
    if (autoFetch && callbackNotice?.status === "connected") {
      void refetchStatus({ loadCalendarsIfConnected: true });
    }
  }, [autoFetch, callbackNotice?.status, refetchStatus]);

  const defaultCandidateId =
    status?.selected_calendar_id ||
    state.calendars.find((cal) => isWritableCalendarRole(cal.access_role))
      ?.id ||
    "";
  const selectedDraftId = connected
    ? userSelectedId !== null &&
      (state.calendars.length === 0 ||
        state.calendars.some((cal) => cal.id === userSelectedId))
      ? userSelectedId
      : defaultCandidateId
    : "";

  const matchedSelectedCalendar = state.calendars.find(
    (cal) => cal.id === status?.selected_calendar_id
  );
  const selectedCalendarDisplayName =
    matchedSelectedCalendar?.summary ||
    status?.selected_calendar_name ||
    status?.selected_calendar_id ||
    null;

  const chosenCalendarItem = state.calendars.find(
    (cal) => cal.id === selectedDraftId
  );
  const canSaveCalendar =
    connected &&
    Boolean(selectedDraftId) &&
    selectedDraftId !== (status?.selected_calendar_id || "") &&
    isWritableCalendarRole(chosenCalendarItem?.access_role) &&
    !state.isSelecting;

  const badgeMeta = !connected
    ? { label: "Not Connected", variant: "outline" as const }
    : status?.requires_calendar_selection
      ? { label: "Select Calendar", variant: "warning" as const }
      : { label: "Connected", variant: "success" as const };

  const callbackErrorMessage =
    callbackNotice?.status === "error"
      ? mapGoogleCalendarCallbackReason(callbackNotice.reason)
      : null;

  const handleConfirmDisconnect = async () => {
    try {
      await disconnect();
      setUserSelectedId(null);
      setIsDisconnectOpen(false);
    } catch {
      // Keep dialog open and show error from state.actionError
    }
  };

  return (
    <section
      aria-labelledby="gcal-integration-heading"
      data-testid="gcal-settings-card"
    >
      <Card className="p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 border-b border-border-soft pb-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5 flex-wrap">
              <h2
                id="gcal-integration-heading"
                className="text-sm font-semibold text-main-text flex items-center gap-2"
              >
                <AppointmentsIcon className="w-4 h-4 text-cherry" />
                <span>Google Calendar Integration</span>
              </h2>
              <Badge variant={badgeMeta.variant} data-testid="gcal-status-badge">
                {badgeMeta.label}
              </Badge>
            </div>
            <p className="text-xs text-secondary-text">
              Optional per-business calendar synchronization. Appointments work
              locally even when Google Calendar is disconnected.
            </p>
          </div>

          {connected && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={state.isDisconnecting || state.isLoadingStatus}
              onClick={() => {
                clearFeedback();
                setIsDisconnectOpen(true);
              }}
              data-testid="gcal-open-disconnect-btn"
            >
              Disconnect
            </Button>
          )}
        </div>

        {callbackNotice?.status === "connected" && (
          <div
            role="status"
            data-testid="gcal-callback-success"
            className="flex items-center justify-between gap-2 p-3 rounded-xl bg-status-success/10 border border-status-success/20 text-status-success text-xs"
          >
            <div className="flex items-center gap-2">
              <CheckCircleIcon className="w-4 h-4 shrink-0" />
              <span className="font-medium">
                Google Calendar account authorized.
                {status?.requires_calendar_selection
                  ? " Choose a calendar below to activate synchronization."
                  : ""}
              </span>
            </div>
            {onDismissCallbackNotice && (
              <button
                type="button"
                onClick={onDismissCallbackNotice}
                aria-label="Dismiss Google Calendar notice"
              >
                <CloseIcon className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        )}

        {callbackErrorMessage && (
          <div
            role="alert"
            data-testid="gcal-callback-error"
            className="flex items-start justify-between gap-2.5 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
          >
            <div className="flex items-start gap-2">
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span className="font-medium">{callbackErrorMessage}</span>
            </div>
            {onDismissCallbackNotice && (
              <button
                type="button"
                onClick={onDismissCallbackNotice}
                aria-label="Dismiss Google Calendar error"
              >
                <CloseIcon className="w-3.5 h-3.5" />
              </button>
            )}
          </div>
        )}

        {state.actionSuccess && (
          <div
            role="status"
            data-testid="gcal-action-success"
            className="flex items-center justify-between gap-2 p-3 rounded-xl bg-status-success/10 border border-status-success/20 text-status-success text-xs"
          >
            <div className="flex items-center gap-2">
              <CheckCircleIcon className="w-4 h-4 shrink-0" />
              <span className="font-medium">{state.actionSuccess}</span>
            </div>
            <button
              type="button"
              onClick={clearFeedback}
              aria-label="Dismiss calendar success message"
            >
              <CloseIcon className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {(state.actionError || state.calendarsError) && (
          <div
            role="alert"
            data-testid="gcal-action-error"
            className="flex items-start gap-2.5 p-3.5 rounded-xl bg-status-error/10 border border-status-error/20 text-status-error text-xs"
          >
            <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
            <span className="font-medium">
              {state.actionError || state.calendarsError}
            </span>
          </div>
        )}

        {state.isLoadingStatus && !status && (
          <div
            aria-busy="true"
            aria-label="Loading Google Calendar integration status"
            className="space-y-3 animate-pulse"
          >
            <div className="h-10 rounded-lg bg-warm-ivory border border-border-soft" />
            <div className="h-9 w-48 rounded-lg bg-warm-ivory border border-border-soft" />
          </div>
        )}

        {state.statusError && !status && (
          <div
            role="alert"
            data-testid="gcal-status-error"
            className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 p-4 rounded-xl bg-status-error/10 border border-status-error/20 text-xs text-status-error"
          >
            <div className="flex items-start gap-2">
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <div>
                <p className="font-semibold">
                  Unable to load Google Calendar status
                </p>
                <p className="mt-0.5">{state.statusError}</p>
              </div>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() =>
                void refetchStatus({ loadCalendarsIfConnected: true })
              }
            >
              Retry
            </Button>
          </div>
        )}

        {!state.isLoadingStatus && !state.statusError && !connected && (
          <div
            className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 p-4 rounded-xl border border-border-main bg-warm-ivory/40"
            data-testid="gcal-disconnected-panel"
          >
            <div className="space-y-1 text-xs">
              <p className="font-semibold text-main-text">
                No Google Calendar connected
              </p>
              <p className="text-secondary-text leading-relaxed">
                Connect any preferred Google account to sync appointments and
                prevent external schedule overlaps.
              </p>
            </div>
            <Button
              type="button"
              variant="primary"
              size="md"
              disabled={state.isConnecting}
              onClick={() => void startConnect(onRedirect)}
              data-testid="gcal-connect-btn"
              className="shrink-0"
            >
              {state.isConnecting
                ? "Redirecting to Google…"
                : "Connect Google Calendar"}
            </Button>
          </div>
        )}

        {connected && status && (
          <div className="space-y-4" data-testid="gcal-connected-panel">
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
              <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
                  Connected Google Account
                </p>
                <p
                  className="mt-1 font-semibold text-main-text truncate"
                  data-testid="gcal-account-email"
                >
                  {status.account_email || "Connected account"}
                </p>
              </div>
              <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40">
                <p className="text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
                  Active Calendar
                </p>
                <p
                  className="mt-1 font-semibold text-main-text truncate"
                  data-testid="gcal-selected-calendar"
                >
                  {selectedCalendarDisplayName || "Selection required"}
                </p>
              </div>
            </div>

            <div className="space-y-2.5 text-xs">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <label
                  htmlFor="gcal-calendar-select"
                  className="block text-[11px] font-semibold uppercase tracking-wider text-secondary-text"
                >
                  Target Google Calendar
                </label>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={state.isLoadingCalendars}
                  onClick={() => void loadCalendars()}
                  data-testid="gcal-refresh-calendars-btn"
                >
                  {state.isLoadingCalendars ? "Loading Calendars…" : "Refresh Calendars"}
                </Button>
              </div>

              {state.calendars.length === 0 && !state.isLoadingCalendars ? (
                <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 p-3 rounded-lg border border-border-main bg-white">
                  <span className="text-secondary-text">
                    Load your Google calendars to choose where bookings are saved.
                  </span>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() => void loadCalendars()}
                  >
                    Load Calendars
                  </Button>
                </div>
              ) : (
                <div className="flex flex-col sm:flex-row sm:items-center gap-2.5">
                  <select
                    id="gcal-calendar-select"
                    value={selectedDraftId}
                    disabled={state.isLoadingCalendars || state.isSelecting}
                    onChange={(e) => {
                      clearFeedback();
                      setUserSelectedId(e.target.value);
                    }}
                    className="flex-1 px-3 py-2 rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30"
                    data-testid="gcal-calendar-select"
                  >
                    <option value="" disabled>
                      Choose a writable Google Calendar…
                    </option>
                    {state.calendars.map((cal) => {
                      const writable = isWritableCalendarRole(cal.access_role);
                      const roleLabel = formatCalendarAccessRole(cal.access_role);
                      const primaryTag = cal.primary ? "Primary • " : "";
                      return (
                        <option
                          key={cal.id}
                          value={cal.id}
                          disabled={!writable}
                        >
                          {`${cal.summary} (${primaryTag}${roleLabel})`}
                        </option>
                      );
                    })}
                  </select>

                  <Button
                    type="button"
                    variant="primary"
                    size="md"
                    disabled={!canSaveCalendar}
                    onClick={() => {
                      void selectCalendar(selectedDraftId).then(() => {
                        setUserSelectedId(null);
                      });
                    }}
                    data-testid="gcal-save-calendar-btn"
                  >
                    {state.isSelecting ? "Saving Calendar…" : "Save Calendar"}
                  </Button>
                </div>
              )}

              <p className="text-[11px] text-secondary-text">
                Read-only calendars cannot host newly booked appointments and are
                disabled.
              </p>
            </div>
          </div>
        )}
      </Card>

      <GoogleCalendarDisconnectDialog
        accountEmail={status?.account_email ?? null}
        selectedCalendarName={selectedCalendarDisplayName}
        isOpen={isDisconnectOpen}
        isDisconnecting={state.isDisconnecting}
        error={isDisconnectOpen ? state.actionError : null}
        onConfirm={handleConfirmDisconnect}
        onCancel={() => {
          clearFeedback();
          setIsDisconnectOpen(false);
        }}
      />
    </section>
  );
}
