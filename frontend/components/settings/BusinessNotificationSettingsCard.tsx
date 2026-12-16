"use client";

import React, { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  SettingsIcon,
} from "@/components/ui/icons";
import { apiClient, isApiClientError, type ApiClient } from "@/lib/api/client";
import { validateAndNormalizeEmail } from "@/lib/validation/validators";
import type { BusinessNotificationSettings } from "@/types/business";

export interface BusinessNotificationSettingsCardProps {
  businessId?: string | null;
  businessName?: string | null;
  client?: ApiClient;
  autoFetch?: boolean;
  initialSettings?: BusinessNotificationSettings | null;
  initialVerificationToken?: string | null;
}

export function BusinessNotificationSettingsCard({
  businessId,
  businessName,
  client = apiClient,
  autoFetch = true,
  initialSettings = null,
  initialVerificationToken = null,
}: BusinessNotificationSettingsCardProps) {
  const [prevBusinessId, setPrevBusinessId] = useState(businessId);
  const [settings, setSettings] = useState<BusinessNotificationSettings | null>(
    initialSettings
  );
  const [emailInput, setEmailInput] = useState(
    initialSettings?.notification_email ?? ""
  );
  const [verificationCode, setVerificationCode] = useState(
    initialVerificationToken ?? ""
  );
  const [isLoading, setIsLoading] = useState(Boolean(autoFetch && businessId && !initialSettings));
  const [isSaving, setIsSaving] = useState(false);
  const [isSendingVerification, setIsSendingVerification] = useState(false);
  const [isVerifying, setIsVerifying] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  if (businessId !== prevBusinessId) {
    setPrevBusinessId(businessId);
    setSettings(initialSettings);
    setEmailInput(initialSettings?.notification_email ?? "");
    setVerificationCode("");
    setErrorMessage(null);
    setSuccessMessage(null);
    setIsLoading(Boolean(autoFetch && businessId && !initialSettings));
  }

  const loadSettings = useCallback(async () => {
    if (!businessId) return;
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const data = await client.getNotificationSettings();
      setSettings(data);
      setEmailInput(data.notification_email ?? "");
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        setErrorMessage(err.message || "Unable to load notification settings.");
      } else {
        setErrorMessage("Unable to load notification settings right now.");
      }
    } finally {
      setIsLoading(false);
    }
  }, [businessId, client]);

  useEffect(() => {
    if (!autoFetch || !businessId) {
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        const data = await client.getNotificationSettings();
        if (!cancelled) {
          setSettings(data);
          setEmailInput(data.notification_email ?? "");
        }
      } catch (err: unknown) {
        if (!cancelled) {
          if (isApiClientError(err)) {
            setErrorMessage(err.message || "Unable to load notification settings.");
          } else {
            setErrorMessage("Unable to load notification settings right now.");
          }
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

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setSuccessMessage(null);

    const trimmed = emailInput.trim();
    let payloadEmail: string | null = null;
    if (trimmed) {
      const emailCheck = validateAndNormalizeEmail(trimmed, "Notification email");
      if (!emailCheck.isValid || !emailCheck.normalized) {
        setErrorMessage(emailCheck.error || "Please enter a valid notification email.");
        return;
      }
      payloadEmail = emailCheck.normalized;
    }

    setIsSaving(true);
    try {
      const updated = await client.updateNotificationSettings({
        notification_email: payloadEmail,
      });
      setSettings(updated);
      setEmailInput(updated.notification_email ?? "");
      if (updated.verification_required) {
        setSuccessMessage(
          "Alternative notification email saved. Verify this address before alerts will be delivered to it."
        );
      } else if (updated.notification_email) {
        setSuccessMessage(
          `Notifications will be sent to ${updated.effective_recipient_email}.`
        );
      } else {
        setSuccessMessage(
          `Notifications reset to your login email (${updated.suggested_login_email || "owner account"}).`
        );
      }
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        setErrorMessage(err.message || "Unable to update notification email.");
      } else {
        setErrorMessage("Network error saving notification email.");
      }
    } finally {
      setIsSaving(false);
    }
  };

  const handleUseLoginEmail = async () => {
    setErrorMessage(null);
    setSuccessMessage(null);
    setIsSaving(true);
    try {
      const updated = await client.updateNotificationSettings({
        notification_email: null,
      });
      setSettings(updated);
      setEmailInput("");
      setVerificationCode("");
      setSuccessMessage(
        `Notifications will use your login email (${updated.suggested_login_email || "owner email"}).`
      );
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        setErrorMessage(err.message || "Unable to reset notification email.");
      } else {
        setErrorMessage("Network error resetting notification email.");
      }
    } finally {
      setIsSaving(false);
    }
  };

  const handleSendVerification = async () => {
    setErrorMessage(null);
    setSuccessMessage(null);
    setIsSendingVerification(true);
    try {
      const res = await client.sendNotificationEmailVerification();
      setSuccessMessage(res.message);
      await loadSettings();
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        setErrorMessage(err.message || "Unable to send verification email.");
      } else {
        setErrorMessage("Network error sending verification email.");
      }
    } finally {
      setIsSendingVerification(false);
    }
  };

  const handleVerifyCode = async (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setSuccessMessage(null);

    const cleanedCode = verificationCode.trim();
    if (cleanedCode.length < 16 || /\s/.test(cleanedCode)) {
      setErrorMessage("Please paste the complete verification code from your email.");
      return;
    }

    setIsVerifying(true);
    try {
      const updated = await client.verifyNotificationEmail({ token: cleanedCode });
      setSettings(updated);
      setVerificationCode("");
      setSuccessMessage(
        `Notification email ${updated.effective_recipient_email} verified and active.`
      );
    } catch (err: unknown) {
      if (isApiClientError(err)) {
        setErrorMessage(err.message || "Invalid or expired verification code.");
      } else {
        setErrorMessage("Network error verifying notification email.");
      }
    } finally {
      setIsVerifying(false);
    }
  };

  const verificationRequired = Boolean(settings?.verification_required);
  const usingCustomVerified = Boolean(
    settings?.notification_email && settings?.notification_email_verified
  );

  const statusBadge = isLoading && !settings
    ? { label: "Loading...", variant: "outline" as const }
    : verificationRequired
      ? { label: "Verification Required", variant: "warning" as const }
      : usingCustomVerified
        ? { label: "Verified Custom Email", variant: "success" as const }
        : { label: "Using Login Email", variant: "success" as const };

  return (
    <section
      aria-labelledby="business-notification-email-heading"
      data-testid="notification-email-settings-card"
    >
      <Card className="p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 border-b border-border-soft pb-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5 flex-wrap">
              <h2
                id="business-notification-email-heading"
                className="text-sm font-semibold text-main-text flex items-center gap-2"
              >
                <SettingsIcon className="w-4 h-4 text-cherry" />
                <span>Business Notification &amp; Account Emails</span>
              </h2>
              <Badge variant={statusBadge.variant} data-testid="notification-email-status-badge">
                {statusBadge.label}
              </Badge>
            </div>
            <p className="text-xs text-secondary-text">
              Your AgentDesk login email, alert notification email, and Google Calendar account
              for <strong>{businessName || "this business"}</strong> work independently.
            </p>
          </div>
        </div>

        {errorMessage && (
          <div
            role="alert"
            className="flex items-center justify-between gap-3 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-status-error text-xs"
          >
            <div className="flex items-start gap-2">
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{errorMessage}</span>
            </div>
            {!settings && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void loadSettings()}
              >
                Retry
              </Button>
            )}
          </div>
        )}

        {successMessage && (
          <div
            role="status"
            className="flex items-start gap-2 p-3 rounded-lg bg-status-success/10 border border-status-success/20 text-status-success text-xs"
          >
            <CheckCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
            <span>{successMessage}</span>
          </div>
        )}

        {/* Independent Email Roles Summary */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <div className="p-3.5 rounded-xl bg-warm-ivory/60 border border-border-soft space-y-1">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
              AgentDesk Login Email
            </span>
            <p className="font-medium text-main-text break-all" data-testid="owner-login-email-value">
              {settings?.suggested_login_email || (isLoading ? "Loading..." : "Unavailable")}
            </p>
            <p className="text-[11px] text-secondary-text">
              Used only to sign in. Suggested as your default notification recipient.
            </p>
          </div>

          <div className="p-3.5 rounded-xl bg-warm-ivory/60 border border-border-soft space-y-1">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-secondary-text">
                Google Calendar Account
              </span>
              <Link
                href="/appointments/settings"
                className="text-[11px] font-medium text-cherry hover:underline"
              >
                Manage Calendar
              </Link>
            </div>
            <p className="font-medium text-main-text break-all" data-testid="calendar-account-email-value">
              {settings?.google_calendar_account_email || "Not connected (optional)"}
            </p>
            <p className="text-[11px] text-secondary-text">
              Separate from login and notification emails.
            </p>
          </div>
        </div>

        {/* Configure Notification Email Form */}
        <form onSubmit={handleSave} noValidate className="space-y-3">
          <div className="space-y-1.5">
            <label
              htmlFor="business-notification-email"
              className="block text-xs font-medium text-main-text"
            >
              Lead &amp; Alert Notification Recipient Email{" "}
              <span className="text-muted-text font-normal">(optional)</span>
            </label>
            <div className="flex flex-col sm:flex-row gap-2.5">
              <input
                id="business-notification-email"
                name="notification_email"
                type="email"
                maxLength={254}
                disabled={isLoading || isSaving}
                value={emailInput}
                onChange={(e) => {
                  setEmailInput(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                  if (successMessage) setSuccessMessage(null);
                }}
                placeholder={
                  settings?.suggested_login_email
                    ? `${settings.suggested_login_email} (leave blank to use login email)`
                    : "alerts@yourbusiness.com"
                }
                className="flex-1 px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
              />
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={isLoading || isSaving}
                data-testid="save-notification-email-button"
              >
                {isSaving ? "Saving..." : "Save Recipient"}
              </Button>
              {settings?.notification_email && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={isLoading || isSaving}
                  onClick={handleUseLoginEmail}
                  data-testid="reset-notification-email-button"
                >
                  Use Login Email
                </Button>
              )}
            </div>
            <p className="text-[11px] text-secondary-text">
              {settings?.delivery_enabled
                ? `Active recipient: ${settings.effective_recipient_email || "Login email"}`
                : "Email alert delivery is paused until the alternative email address below is verified."}
            </p>
          </div>
        </form>

        {/* Alternative Notification Email Verification Panel */}
        {verificationRequired && (
          <div
            className="p-4 rounded-xl border border-amber-200 bg-amber-50/70 space-y-3"
            data-testid="notification-verification-panel"
          >
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2">
              <div className="space-y-0.5">
                <p className="text-xs font-semibold text-main-text">
                  Verify Alternative Notification Email
                </p>
                <p className="text-[11px] text-secondary-text">
                  Send a verification code to <strong>{settings?.notification_email}</strong> and paste it below to enable alert delivery.
                </p>
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={isSendingVerification || isVerifying}
                onClick={handleSendVerification}
                data-testid="send-notification-verification-button"
              >
                {isSendingVerification ? "Sending..." : "Send Verification Email"}
              </Button>
            </div>

            <form onSubmit={handleVerifyCode} noValidate className="flex flex-col sm:flex-row gap-2">
              <label htmlFor="notification-verification-code" className="sr-only">
                Verification code
              </label>
              <input
                id="notification-verification-code"
                name="verification_code"
                type="text"
                autoComplete="off"
                spellCheck={false}
                disabled={isVerifying}
                value={verificationCode}
                onChange={(e) => {
                  setVerificationCode(e.target.value);
                  if (errorMessage) setErrorMessage(null);
                }}
                placeholder="Paste verification code from email"
                className="flex-1 px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text font-mono focus:outline-none focus:ring-2 focus:ring-cherry/30"
              />
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={isVerifying}
                data-testid="confirm-notification-verification-button"
              >
                {isVerifying ? "Verifying..." : "Verify Email"}
              </Button>
            </form>
          </div>
        )}
      </Card>
    </section>
  );
}
