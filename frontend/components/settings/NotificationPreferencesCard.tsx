"use client";

import React, { useEffect, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  BellIcon,
  CheckCircleIcon,
} from "@/components/ui/icons";
import { apiClient, isApiClientError, type ApiClient } from "@/lib/api/client";
import { normalizePakistaniPhone } from "@/lib/validation/validators";
import type {
  NotificationEventPreferencesMap,
  NotificationEventType,
  NotificationPreferences,
} from "@/types/notifications";

export interface NotificationPreferencesCardProps {
  businessId?: string | null;
  client?: ApiClient;
  autoFetch?: boolean;
  initialPreferences?: NotificationPreferences | null;
}

const EVENT_METADATA: Array<{
  key: NotificationEventType;
  label: string;
  description: string;
}> = [
  {
    key: "hot_lead",
    label: "Hot lead captured",
    description:
      "Immediate dashboard and optional SMS alerts when a lead qualifies as hot. Lead capture emails stay active without duplicate emails.",
  },
  {
    key: "booking_created",
    label: "Appointment booked",
    description: "Alert when a customer or staff member creates a new appointment.",
  },
  {
    key: "booking_cancelled",
    label: "Appointment cancelled",
    description: "Alert when an existing appointment is cancelled.",
  },
  {
    key: "booking_rescheduled",
    label: "Appointment rescheduled",
    description: "Alert when an appointment date, time, or duration changes.",
  },
  {
    key: "integration_disconnected",
    label: "Integration disconnected",
    description:
      "Alert if WhatsApp Business Cloud API or Google Calendar is disconnected.",
  },
  {
    key: "knowledge_file_failed",
    label: "Knowledge upload failed",
    description:
      "Alert if an uploaded FAQ or document fails processing and needs attention.",
  },
];

const DEFAULT_EVENTS: NotificationEventPreferencesMap = {
  hot_lead: true,
  booking_created: true,
  booking_cancelled: true,
  booking_rescheduled: true,
  integration_disconnected: true,
  knowledge_file_failed: true,
};

function formatSmsProviderLabel(provider: string): string {
  switch (provider) {
    case "twilio":
      return "Live SMS (Twilio)";
    case "mock":
      return "Test Mode";
    default:
      return "Preview Mode";
  }
}

export function NotificationPreferencesCard({
  businessId,
  client = apiClient,
  autoFetch = true,
  initialPreferences = null,
}: NotificationPreferencesCardProps) {
  const [prevBusinessId, setPrevBusinessId] = useState(businessId);
  const [prefs, setPrefs] = useState<NotificationPreferences | null>(
    initialPreferences
  );
  const [inAppEnabled, setInAppEnabled] = useState(
    initialPreferences?.in_app_enabled ?? true
  );
  const [emailEnabled, setEmailEnabled] = useState(
    initialPreferences?.email_enabled ?? true
  );
  const [smsEnabled, setSmsEnabled] = useState(
    initialPreferences?.sms_enabled ?? false
  );
  const [smsPhoneInput, setSmsPhoneInput] = useState(
    initialPreferences?.sms_phone_number ?? ""
  );
  const [events, setEvents] = useState<NotificationEventPreferencesMap>(
    initialPreferences?.events ?? DEFAULT_EVENTS
  );
  const [isLoading, setIsLoading] = useState(
    Boolean(autoFetch && businessId && !initialPreferences)
  );
  const [isSaving, setIsSaving] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  if (businessId !== prevBusinessId) {
    setPrevBusinessId(businessId);
    setPrefs(initialPreferences);
    setInAppEnabled(initialPreferences?.in_app_enabled ?? true);
    setEmailEnabled(initialPreferences?.email_enabled ?? true);
    setSmsEnabled(initialPreferences?.sms_enabled ?? false);
    setSmsPhoneInput(initialPreferences?.sms_phone_number ?? "");
    setEvents(initialPreferences?.events ?? DEFAULT_EVENTS);
    setErrorMessage(null);
    setSuccessMessage(null);
    setIsLoading(Boolean(autoFetch && businessId && !initialPreferences));
  }

  useEffect(() => {
    if (!autoFetch || !businessId) {
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const data = await client.getNotificationPreferences();
        if (!cancelled) {
          setPrefs(data);
          setInAppEnabled(data.in_app_enabled);
          setEmailEnabled(data.email_enabled);
          setSmsEnabled(data.sms_enabled);
          setSmsPhoneInput(data.sms_phone_number ?? "");
          setEvents({ ...DEFAULT_EVENTS, ...data.events });
        }
      } catch (err: unknown) {
        if (!cancelled) {
          setErrorMessage(
            isApiClientError(err)
              ? err.message || "Unable to load alert preferences."
              : "Unable to load alert preferences right now."
          );
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [autoFetch, businessId, client]);

  function handleToggleEvent(key: NotificationEventType) {
    setEvents((prev) => ({
      ...prev,
      [key]: !prev[key],
    }));
  }

  async function handleSavePreferences(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setErrorMessage(null);
    setSuccessMessage(null);

    const trimmedSms = smsPhoneInput.trim();
    let normalizedSmsPhone: string | null = null;
    if (trimmedSms.length > 0) {
      const check = normalizePakistaniPhone(trimmedSms, "SMS mobile number");
      if (!check.isValid || !check.normalized) {
        setErrorMessage(
          check.error ||
            "Please enter a valid Pakistani mobile number (+923XXXXXXXXX)."
        );
        return;
      }
      normalizedSmsPhone = check.normalized;
    }

    if (smsEnabled && !normalizedSmsPhone) {
      setErrorMessage(
        "Enter a valid Pakistani mobile number (+923XXXXXXXXX) before enabling SMS alerts."
      );
      return;
    }

    setIsSaving(true);
    try {
      const updated = await client.updateNotificationPreferences({
        in_app_enabled: inAppEnabled,
        email_enabled: emailEnabled,
        sms_enabled: smsEnabled,
        sms_phone_number: normalizedSmsPhone,
        events,
      });
      setPrefs(updated);
      setInAppEnabled(updated.in_app_enabled);
      setEmailEnabled(updated.email_enabled);
      setSmsEnabled(updated.sms_enabled);
      setSmsPhoneInput(updated.sms_phone_number ?? "");
      setEvents({ ...DEFAULT_EVENTS, ...updated.events });
      setSuccessMessage("Notification channels and event alerts saved.");
    } catch (err: unknown) {
      setErrorMessage(
        isApiClientError(err)
          ? err.message || "Unable to update notification preferences."
          : "Unable to update notification preferences right now."
      );
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <Card className="p-6 space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-border-soft pb-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <BellIcon className="w-4 h-4 text-cherry" />
            <h2 className="text-sm font-semibold text-main-text">
              Alert Channels &amp; Event Preferences
            </h2>
            <Badge variant={inAppEnabled ? "success" : "default"}>
              {inAppEnabled ? "In-App Bell On" : "In-App Bell Off"}
            </Badge>
            <Badge variant={prefs?.sms_delivery_ready ? "success" : "default"}>
              {smsEnabled ? "SMS Optional On" : "SMS Off"}
            </Badge>
          </div>
          <p className="text-xs text-secondary-text">
            Choose how you receive important alerts across the dashboard bell,
            verified notification email, and optional Pakistani mobile SMS.
          </p>
        </div>
      </div>

      {isLoading && (
        <div className="h-24 rounded-lg bg-warm-ivory animate-pulse" aria-busy="true" />
      )}

      {errorMessage && (
        <div
          role="alert"
          className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs"
        >
          <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{errorMessage}</span>
        </div>
      )}

      {successMessage && (
        <div
          role="status"
          className="flex items-start gap-2.5 p-3 rounded-lg bg-status-success/10 border border-status-success/20 text-status-success text-xs"
        >
          <CheckCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
          <span>{successMessage}</span>
        </div>
      )}

      <form onSubmit={handleSavePreferences} noValidate className="space-y-5">
        {/* Channels */}
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <label className="p-3.5 rounded-lg border border-border-main bg-warm-ivory/40 flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={inAppEnabled}
              onChange={(e) => setInAppEnabled(e.target.checked)}
              className="mt-0.5 rounded border-border-main text-cherry focus:ring-cherry"
            />
            <div className="space-y-0.5">
              <span className="block text-xs font-semibold text-main-text">
                In-App Bell Alerts
              </span>
              <span className="block text-[11px] text-secondary-text">
                Show unread badges and event history inside the header bell.
              </span>
            </div>
          </label>

          <label className="p-3.5 rounded-lg border border-border-main bg-warm-ivory/40 flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={emailEnabled}
              onChange={(e) => setEmailEnabled(e.target.checked)}
              className="mt-0.5 rounded border-border-main text-cherry focus:ring-cherry"
            />
            <div className="space-y-0.5">
              <span className="block text-xs font-semibold text-main-text">
                Email Alerts
              </span>
              <span className="block text-[11px] text-secondary-text">
                {prefs?.effective_email_recipient
                  ? `Delivering to ${prefs.effective_email_recipient}`
                  : "Verify alternative notification email above to enable delivery."}
              </span>
            </div>
          </label>

          <label className="p-3.5 rounded-lg border border-border-main bg-warm-ivory/40 flex items-start gap-3 cursor-pointer">
            <input
              type="checkbox"
              checked={smsEnabled}
              onChange={(e) => setSmsEnabled(e.target.checked)}
              className="mt-0.5 rounded border-border-main text-cherry focus:ring-cherry"
            />
            <div className="space-y-0.5">
              <span className="block text-xs font-semibold text-main-text">
                Optional SMS Alerts
              </span>
              <span className="block text-[11px] text-secondary-text">
                Off by default. Mode: {formatSmsProviderLabel(prefs?.sms_provider ?? "console")}
              </span>
            </div>
          </label>
        </div>

        {/* Optional SMS Mobile Input */}
        <div className="space-y-1.5">
          <label
            htmlFor="notification-sms-phone-input"
            className="block text-xs font-medium text-main-text"
          >
            Pakistani Mobile Number for Optional SMS Alerts{" "}
            {smsEnabled ? (
              <span className="text-cherry">*</span>
            ) : (
              <span className="text-muted-text font-normal">(optional)</span>
            )}
          </label>
          <input
            id="notification-sms-phone-input"
            type="tel"
            value={smsPhoneInput}
            onChange={(e) => {
              setSmsPhoneInput(e.target.value);
              if (errorMessage) setErrorMessage(null);
            }}
            placeholder="03001234567 or +923001234567"
            className="w-full sm:max-w-sm rounded-lg border border-border-main bg-white px-3 py-2 text-xs text-main-text placeholder:text-muted-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
          />
          <p className="text-[11px] text-secondary-text">
            Mobile numbers only (stored as +923XXXXXXXXX). Landlines like 021 are
            not accepted. Leave blank if SMS alerts remain disabled.
          </p>
        </div>

        {/* Event Toggles */}
        <div className="space-y-2.5">
          <h3 className="text-xs font-semibold text-main-text">
            Events to Notify Me About
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
            {EVENT_METADATA.map((ev) => (
              <label
                key={ev.key}
                className="p-3 rounded-lg border border-border-main bg-white flex items-start gap-2.5 cursor-pointer hover:border-cherry/40 transition"
              >
                <input
                  type="checkbox"
                  checked={Boolean(events[ev.key])}
                  onChange={() => handleToggleEvent(ev.key)}
                  className="mt-0.5 rounded border-border-main text-cherry focus:ring-cherry"
                />
                <div className="space-y-0.5">
                  <span className="block text-xs font-medium text-main-text">
                    {ev.label}
                  </span>
                  <span className="block text-[11px] text-secondary-text leading-relaxed">
                    {ev.description}
                  </span>
                </div>
              </label>
            ))}
          </div>
        </div>

        <div className="flex justify-end">
          <Button type="submit" size="sm" disabled={isSaving}>
            {isSaving ? "Saving Preferences..." : "Save Alert Preferences"}
          </Button>
        </div>
      </form>
    </Card>
  );
}
