"use client";

import React, { useEffect, useState } from "react";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  CloseIcon,
  ConversationsIcon,
  RefreshIcon,
} from "@/components/ui/icons";
import type { WhatsAppStore } from "@/lib/whatsapp/whatsapp-store";
import { useWhatsApp } from "@/lib/whatsapp/use-whatsapp";
import { validateWhatsAppConnectDraft } from "@/types/whatsapp";
import { WhatsAppDisconnectDialog } from "./WhatsAppDisconnectDialog";

export interface WhatsAppSettingsCardProps {
  businessId?: string | null;
  store?: WhatsAppStore;
  autoFetch?: boolean;
}

/**
 * Owner-only WhatsApp Cloud API integration card for connecting, inspecting status,
 * updating credentials, and disconnecting without retaining access tokens in browser storage.
 */
export function WhatsAppSettingsCard({
  businessId,
  store,
  autoFetch = true,
}: WhatsAppSettingsCardProps) {
  const {
    state,
    refetchStatus,
    connect,
    disconnect,
    clearFeedback,
  } = useWhatsApp({
    businessId,
    store,
    enabled: autoFetch,
  });

  const status = state.status;
  const connected = Boolean(status?.connected);

  const [prevBusinessId, setPrevBusinessId] = useState(businessId);
  const [phoneNumberId, setPhoneNumberId] = useState("");
  const [wabaId, setWabaId] = useState("");
  const [displayPhoneNumber, setDisplayPhoneNumber] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [isEditingConnected, setIsEditingConnected] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [isDisconnectOpen, setIsDisconnectOpen] = useState(false);

  // Clear ephemeral form & token immediately when switching workspaces
  if (businessId !== prevBusinessId) {
    setPrevBusinessId(businessId);
    setAccessToken("");
    setLocalError(null);
    setIsEditingConnected(false);
    setPhoneNumberId("");
    setWabaId("");
    setDisplayPhoneNumber("");
  }

  // Ensure token state is wiped if component unmounts mid-entry
  useEffect(() => {
    return () => {
      setAccessToken("");
    };
  }, []);

  const openUpdateForm = () => {
    clearFeedback();
    setLocalError(null);
    setPhoneNumberId(status?.phone_number_id || "");
    setWabaId(status?.waba_id || "");
    setDisplayPhoneNumber(status?.display_phone_number || "");
    setAccessToken("");
    setIsEditingConnected(true);
  };

  const closeUpdateForm = () => {
    setAccessToken("");
    setLocalError(null);
    setIsEditingConnected(false);
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    clearFeedback();
    setLocalError(null);

    const draft = {
      phoneNumberId,
      wabaId,
      displayPhoneNumber,
      accessToken,
    };
    const validation = validateWhatsAppConnectDraft(draft);
    if (validation.error) {
      setLocalError(validation.error);
      return;
    }

    try {
      await connect(draft);
      setAccessToken("");
      setLocalError(null);
      setIsEditingConnected(false);
    } catch {
      // Error surfaced via store actionError (already sanitized)
    }
  };

  const handleConfirmDisconnect = async () => {
    try {
      await disconnect();
      setAccessToken("");
      setIsEditingConnected(false);
      setIsDisconnectOpen(false);
    } catch {
      // Error surfaced inside dialog
    }
  };

  const badgeMeta = state.isLoadingStatus && !status
    ? { label: "Checking...", variant: "outline" as const }
    : connected
      ? { label: "Connected", variant: "success" as const }
      : { label: "Not Connected", variant: "outline" as const };

  const visibleError = localError || state.actionError;
  const showForm = !connected || isEditingConnected;

  return (
    <section
      aria-labelledby="whatsapp-integration-heading"
      data-testid="whatsapp-settings-card"
    >
      <Card className="p-6 space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3 border-b border-border-soft pb-4">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5 flex-wrap">
              <h2
                id="whatsapp-integration-heading"
                className="text-sm font-semibold text-main-text flex items-center gap-2"
              >
                <ConversationsIcon className="w-4 h-4 text-cherry" />
                <span>WhatsApp Cloud API Integration</span>
              </h2>
              <Badge variant={badgeMeta.variant} data-testid="whatsapp-status-badge">
                {badgeMeta.label}
              </Badge>
            </div>
            <p className="text-xs text-secondary-text">
              Connect your Meta WhatsApp Business phone number so AgentDesk can
              receive and respond to customer messages automatically.
            </p>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={state.isLoadingStatus || state.isConnecting || state.isDisconnecting}
              onClick={() => void refetchStatus()}
              aria-label="Refresh WhatsApp status"
            >
              <RefreshIcon className="w-3.5 h-3.5" />
            </Button>
            {connected && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={state.isDisconnecting || state.isLoadingStatus}
                data-testid="whatsapp-disconnect-button"
                onClick={() => {
                  clearFeedback();
                  setIsDisconnectOpen(true);
                }}
                className="text-status-error border-status-error/30 hover:bg-status-error/10"
              >
                Disconnect
              </Button>
            )}
          </div>
        </div>

        {/* Status Load Error */}
        {state.statusError && (
          <div
            role="alert"
            data-testid="whatsapp-status-error"
            className="flex items-center justify-between gap-3 p-3.5 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
          >
            <div className="flex items-center gap-2">
              <AlertCircleIcon className="w-4 h-4 shrink-0" />
              <span>{state.statusError}</span>
            </div>
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void refetchStatus()}
            >
              Retry
            </Button>
          </div>
        )}

        {/* Action Feedback Banners */}
        {state.actionSuccess && (
          <div
            role="status"
            data-testid="whatsapp-action-success"
            className="flex items-center justify-between gap-2 p-3 rounded-lg bg-status-success/10 border border-status-success/20 text-xs text-status-success"
          >
            <div className="flex items-center gap-2">
              <CheckCircleIcon className="w-4 h-4 shrink-0" />
              <span>{state.actionSuccess}</span>
            </div>
            <button
              type="button"
              onClick={clearFeedback}
              className="p-0.5 rounded hover:bg-status-success/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
              aria-label="Dismiss success notice"
            >
              <CloseIcon className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {visibleError && (
          <div
            role="alert"
            data-testid="whatsapp-action-error"
            className="flex items-center justify-between gap-2 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
          >
            <div className="flex items-center gap-2">
              <AlertCircleIcon className="w-4 h-4 shrink-0" />
              <span>{visibleError}</span>
            </div>
            <button
              type="button"
              onClick={() => {
                setLocalError(null);
                clearFeedback();
              }}
              className="p-0.5 rounded hover:bg-status-error/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry/40"
              aria-label="Dismiss error notice"
            >
              <CloseIcon className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Connected Summary (no tokens or secrets ever displayed) */}
        {connected && status && (
          <div
            className="p-4 rounded-xl border border-border-main bg-warm-ivory/40 space-y-3"
            data-testid="whatsapp-connected-summary"
          >
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
              <div className="space-y-1 min-w-0">
                <p className="text-xs font-semibold text-main-text">
                  Connected Number:{" "}
                  <span data-testid="whatsapp-display-phone">
                    {status.display_phone_number || status.phone_number_id}
                  </span>
                </p>
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-secondary-text">
                  <span>
                    Phone Number ID:{" "}
                    <code className="font-mono text-main-text">
                      {status.phone_number_id}
                    </code>
                  </span>
                  {status.waba_id && (
                    <span>
                      WABA ID:{" "}
                      <code className="font-mono text-main-text">
                        {status.waba_id}
                      </code>
                    </span>
                  )}
                  <span>
                    Provider:{" "}
                    <strong className="uppercase text-main-text">
                      {status.whatsapp_provider}
                    </strong>
                  </span>
                </div>
              </div>

              <div className="flex items-center gap-2 flex-wrap shrink-0">
                <Badge
                  variant={status.webhook_configured ? "success" : "warning"}
                  className="text-[10px]"
                >
                  {status.webhook_configured
                    ? "Webhook Ready"
                    : "Webhook Secrets Unset"}
                </Badge>
                {!isEditingConnected && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    data-testid="whatsapp-edit-credentials-button"
                    onClick={openUpdateForm}
                  >
                    Update Credentials
                  </Button>
                )}
              </div>
            </div>

            {status.connected_at && (
              <p className="text-[11px] text-muted-text">
                Connected since{" "}
                {new Date(status.connected_at).toLocaleString()}
              </p>
            )}
          </div>
        )}

        {/* Connect / Update Credentials Form */}
        {showForm && (
          <form
            onSubmit={handleSubmit}
            noValidate
            className="space-y-4 pt-1"
            data-testid="whatsapp-connect-form"
          >
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label
                  htmlFor="whatsapp-phone-number-id"
                  className="block text-xs font-medium text-main-text"
                >
                  Phone Number ID <span className="text-cherry">*</span>
                </label>
                <input
                  id="whatsapp-phone-number-id"
                  name="phone_number_id"
                  type="text"
                  required
                  disabled={state.isConnecting}
                  value={phoneNumberId}
                  onChange={(e) => setPhoneNumberId(e.target.value)}
                  placeholder="e.g. 109876543210987"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
                />
                <p className="text-[11px] text-secondary-text">
                  Found in Meta Developer App &rarr; WhatsApp &rarr; API Setup.
                </p>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="whatsapp-waba-id"
                  className="block text-xs font-medium text-main-text"
                >
                  WhatsApp Business Account ID (WABA ID){" "}
                  <span className="text-muted-text font-normal">(optional)</span>
                </label>
                <input
                  id="whatsapp-waba-id"
                  name="waba_id"
                  type="text"
                  disabled={state.isConnecting}
                  value={wabaId}
                  onChange={(e) => {
                    setWabaId(e.target.value);
                    if (localError) setLocalError(null);
                  }}
                  placeholder="e.g. 987654321098765"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
                />
                <p className="text-[11px] text-secondary-text">
                  Shown directly beneath your Phone Number ID in Meta API Setup.
                </p>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="whatsapp-display-phone"
                  className="block text-xs font-medium text-main-text"
                >
                  Display Phone Number
                </label>
                <input
                  id="whatsapp-display-phone"
                  name="display_phone_number"
                  type="tel"
                  maxLength={32}
                  disabled={state.isConnecting}
                  value={displayPhoneNumber}
                  onChange={(e) => setDisplayPhoneNumber(e.target.value)}
                  placeholder="+92 300 1234567 (optional)"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
                />
                <p className="text-[11px] text-secondary-text">
                  Optional. Leave blank to populate automatically from Meta when verified.
                </p>
              </div>

              <div className="space-y-1.5">
                <label
                  htmlFor="whatsapp-access-token"
                  className="block text-xs font-medium text-main-text"
                >
                  Permanent Access Token <span className="text-cherry">*</span>
                </label>
                <input
                  id="whatsapp-access-token"
                  name="access_token"
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  required
                  disabled={state.isConnecting}
                  value={accessToken}
                  onChange={(e) => setAccessToken(e.target.value)}
                  placeholder="Paste Meta Cloud API token"
                  className="w-full px-3 py-2 text-xs rounded-lg border border-border-main bg-white text-main-text focus:outline-none focus:ring-2 focus:ring-cherry/30 focus:border-cherry"
                />
                <p className="text-[11px] text-secondary-text">
                  Use a permanent System User token from Meta Business Settings (not a 24-hour test token). Stored encrypted and never saved in your browser.
                </p>
              </div>
            </div>

            <div className="flex items-center justify-end gap-2.5 pt-2 border-t border-border-soft">
              {isEditingConnected && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={state.isConnecting}
                  onClick={closeUpdateForm}
                >
                  Cancel
                </Button>
              )}
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={state.isConnecting || state.isDisconnecting}
                data-testid="whatsapp-connect-submit"
              >
                {state.isConnecting
                  ? "Verifying & Connecting..."
                  : connected
                    ? "Verify & Update Credentials"
                    : "Verify & Connect WhatsApp"}
              </Button>
            </div>
          </form>
        )}
      </Card>

      <WhatsAppDisconnectDialog
        phoneNumberId={status?.phone_number_id ?? null}
        displayPhoneNumber={status?.display_phone_number ?? null}
        isOpen={isDisconnectOpen}
        isDisconnecting={state.isDisconnecting}
        error={isDisconnectOpen ? state.actionError : null}
        onConfirm={handleConfirmDisconnect}
        onCancel={() => {
          if (!state.isDisconnecting) {
            setIsDisconnectOpen(false);
            clearFeedback();
          }
        }}
      />
    </section>
  );
}
