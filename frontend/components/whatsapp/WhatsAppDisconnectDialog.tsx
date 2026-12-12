"use client";

import React, { useEffect } from "react";
import { Button } from "@/components/ui/Button";
import { AlertCircleIcon, CloseIcon } from "@/components/ui/icons";

export interface WhatsAppDisconnectDialogProps {
  phoneNumberId: string | null;
  displayPhoneNumber: string | null;
  isOpen: boolean;
  isDisconnecting: boolean;
  error: string | null;
  onConfirm: () => void | Promise<void>;
  onCancel: () => void;
}

/**
 * Confirmation modal shown before disconnecting WhatsApp Cloud API from a business.
 * Explains that stored credentials will be cleared while existing conversation history,
 * messages, webhook events, and delivery statuses remain intact.
 */
export function WhatsAppDisconnectDialog({
  phoneNumberId,
  displayPhoneNumber,
  isOpen,
  isDisconnecting,
  error,
  onConfirm,
  onCancel,
}: WhatsAppDisconnectDialogProps) {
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
      aria-labelledby="whatsapp-disconnect-dialog-title"
      aria-describedby="whatsapp-disconnect-dialog-description"
      data-testid="whatsapp-disconnect-dialog"
    >
      <div className="w-full max-w-md rounded-2xl bg-white border border-border-main shadow-2xl overflow-hidden">
        <header className="px-5 py-4 border-b border-border-main bg-warm-ivory flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2
              id="whatsapp-disconnect-dialog-title"
              className="text-sm font-semibold text-main-text"
            >
              Disconnect WhatsApp Integration
            </h2>
            <p className="text-[11px] text-secondary-text">
              Disable WhatsApp messaging and clear stored API credentials.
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
              data-testid="whatsapp-disconnect-dialog-error"
              className="flex items-start gap-2.5 p-3 rounded-lg bg-status-error/10 border border-status-error/20 text-xs text-status-error"
            >
              <AlertCircleIcon className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          <p
            id="whatsapp-disconnect-dialog-description"
            className="text-xs text-secondary-text leading-relaxed"
          >
            Disconnecting disables automated WhatsApp replies and clears the
            encrypted access token stored for this workspace. Your existing
            conversations, messages, webhook events, and delivery statuses will{" "}
            <strong>not</strong> be deleted.
          </p>

          {(displayPhoneNumber || phoneNumberId) && (
            <div className="p-3.5 rounded-xl border border-border-main bg-warm-ivory/40 space-y-2 text-xs">
              {displayPhoneNumber && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-secondary-text">Display Number</span>
                  <span className="font-semibold text-main-text truncate">
                    {displayPhoneNumber}
                  </span>
                </div>
              )}
              {phoneNumberId && (
                <div className="flex items-center justify-between gap-2">
                  <span className="text-secondary-text">Phone Number ID</span>
                  <span className="font-mono text-[11px] font-medium text-main-text truncate">
                    {phoneNumberId}
                  </span>
                </div>
              )}
            </div>
          )}

          <div className="flex items-center justify-end gap-2.5 pt-2 border-t border-border-soft">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={isDisconnecting}
              onClick={onCancel}
            >
              Cancel
            </Button>
            <Button
              type="button"
              variant="primary"
              size="sm"
              disabled={isDisconnecting}
              data-testid="whatsapp-disconnect-confirm-button"
              onClick={() => void onConfirm()}
            >
              {isDisconnecting ? "Disconnecting..." : "Confirm Disconnect"}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
}
