"use client";

import React, { useEffect, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import {
  AlertCircleIcon,
  CheckCircleIcon,
  CloseIcon,
  ConversationsIcon,
  ExternalLinkIcon,
  PlusIcon,
  RefreshIcon,
  SparklesIcon,
  TrashIcon,
} from "@/components/ui/icons";
import { apiClient, isApiClientError } from "@/lib/api/client";
import {
  buildPublicChatShareUrl,
  buildWidgetEmbedSnippet,
  MAX_ALLOWED_BUSINESS_ORIGINS,
  validateOriginDraftInput,
} from "@/lib/widget/setup-helpers";
import type { AgentConfigResponse } from "@/types/agents";
import type { BusinessWidgetSettings } from "@/types/business";

export interface WebChatWidgetSetupCardProps {
  businessId?: string | null;
  businessName?: string | null;
  onOpenPreview?: () => void;
}

function getToneDisplayName(tone: string | undefined): string {
  switch (tone) {
    case "professional":
      return "Professional";
    case "friendly":
      return "Friendly";
    case "concise":
      return "Concise";
    default:
      return "Helpful";
  }
}

function formatLanguageSummary(languages: readonly string[] | undefined): string {
  if (!languages || languages.length === 0) {
    return "English, Urdu";
  }
  return languages
    .map((code) => (code.toLowerCase() === "ur" ? "Urdu" : code.toLowerCase() === "en" ? "English" : code))
    .join(" → ");
}

/**
 * Owner-facing dashboard setup card for:
 * - Public shareable customer chat link (`/chat/{public_widget_id}`)
 * - Website embed snippet (`widget-loader.js`) & step-by-step instructions
 * - Approved website domains (`allowed_origins`)
 * - Public Widget ID rotation and quick preview / agent behavior link
 */
export function WebChatWidgetSetupCard({
  businessId,
  businessName,
  onOpenPreview,
}: WebChatWidgetSetupCardProps) {
  const [widgetSettings, setWidgetSettings] = useState<BusinessWidgetSettings | null>(null);
  const [agentConfig, setAgentConfig] = useState<AgentConfigResponse | null>(null);
  const [isLoading, setIsLoading] = useState(Boolean(businessId));
  const [isSavingOrigins, setIsSavingOrigins] = useState(false);
  const [isRotating, setIsRotating] = useState(false);

  const [originDraft, setOriginDraft] = useState("");
  const [originError, setOriginError] = useState<string | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);
  const [successNotice, setSuccessNotice] = useState<string | null>(null);
  const [copiedTarget, setCopiedTarget] = useState<"link" | "embed" | null>(null);
  const [isRotateDialogOpen, setIsRotateDialogOpen] = useState(false);

  const frontendOrigin = useSyncExternalStore(
    () => () => {},
    () => (typeof window !== "undefined" ? window.location.origin : ""),
    () => ""
  );

  const applySetupData = (
    widgetRes: BusinessWidgetSettings,
    agentRes: AgentConfigResponse | null
  ) => {
    if (widgetRes.business_id !== businessId) {
      return;
    }
    setWidgetSettings(widgetRes);
    if (agentRes && agentRes.business_id === businessId) {
      setAgentConfig(agentRes);
    }
  };

  const handleManualRefresh = async () => {
    if (!businessId) return;
    setIsLoading(true);
    setApiError(null);
    try {
      const [widgetRes, agentRes] = await Promise.all([
        apiClient.getWidgetSettings(),
        apiClient.getAgentConfig().catch(() => null),
      ]);
      applySetupData(widgetRes, agentRes);
    } catch (err) {
      const message = isApiClientError(err)
        ? err.message
        : "Unable to load web chat settings right now.";
      setApiError(message);
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    if (!businessId) {
      return;
    }
    let cancelled = false;
    void Promise.all([
      apiClient.getWidgetSettings(),
      apiClient.getAgentConfig().catch(() => null),
    ])
      .then(([widgetRes, agentRes]) => {
        if (cancelled || widgetRes.business_id !== businessId) {
          return;
        }
        setWidgetSettings(widgetRes);
        if (agentRes && agentRes.business_id === businessId) {
          setAgentConfig(agentRes);
        }
      })
      .catch((err) => {
        if (cancelled) return;
        const message = isApiClientError(err)
          ? err.message
          : "Unable to load web chat settings right now.";
        setApiError(message);
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [businessId]);

  const handleCopyText = async (text: string, target: "link" | "embed") => {
    if (!text) return;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        setCopiedTarget(target);
        window.setTimeout(() => {
          setCopiedTarget((current) => (current === target ? null : current));
        }, 2500);
      }
    } catch {
      setApiError("Could not copy automatically. Please highlight and copy the text manually.");
    }
  };

  const handleAddOrigin = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!widgetSettings) return;

    setOriginError(null);
    setApiError(null);
    setSuccessNotice(null);

    const validation = validateOriginDraftInput(
      originDraft,
      widgetSettings.allowed_origins
    );
    if (!validation.valid || !validation.origin) {
      setOriginError(validation.error);
      return;
    }

    const nextOrigins = [...widgetSettings.allowed_origins, validation.origin];
    setIsSavingOrigins(true);
    try {
      const updated = await apiClient.updateWidgetOrigins({
        allowed_origins: nextOrigins,
      });
      setWidgetSettings(updated);
      setOriginDraft("");
      setSuccessNotice(`Added ${validation.origin} to approved websites.`);
    } catch (err) {
      setApiError(
        isApiClientError(err)
          ? err.message
          : "Could not save approved website. Please check the URL and try again."
      );
    } finally {
      setIsSavingOrigins(false);
    }
  };

  const handleRemoveOrigin = async (originToRemove: string) => {
    if (!widgetSettings) return;
    setOriginError(null);
    setApiError(null);
    setSuccessNotice(null);

    const nextOrigins = widgetSettings.allowed_origins.filter(
      (origin) => origin !== originToRemove
    );
    setIsSavingOrigins(true);
    try {
      const updated = await apiClient.updateWidgetOrigins({
        allowed_origins: nextOrigins,
      });
      setWidgetSettings(updated);
      setSuccessNotice(`Removed ${originToRemove} from approved websites.`);
    } catch (err) {
      setApiError(
        isApiClientError(err)
          ? err.message
          : "Could not remove website right now. Please try again."
      );
    } finally {
      setIsSavingOrigins(false);
    }
  };

  const handleRotateWidgetId = async () => {
    setApiError(null);
    setSuccessNotice(null);
    setIsRotating(true);
    try {
      const rotated = await apiClient.rotateWidgetId();
      setWidgetSettings((prev) =>
        prev
          ? {
              ...prev,
              public_widget_id: rotated.public_widget_id,
              widget_token_version: rotated.widget_token_version,
              updated_at: rotated.updated_at,
            }
          : null
      );
      setIsRotateDialogOpen(false);
      setSuccessNotice(
        "Generated a new public chat link and widget ID. Previous links and un-updated website snippets are now disabled."
      );
    } catch (err) {
      setApiError(
        isApiClientError(err)
          ? err.message
          : "Could not reset the public chat link right now."
      );
    } finally {
      setIsRotating(false);
    }
  };

  const publicChatUrl = buildPublicChatShareUrl(
    frontendOrigin,
    widgetSettings?.public_widget_id
  );
  const embedSnippet = buildWidgetEmbedSnippet(
    frontendOrigin,
    widgetSettings?.public_widget_id
  );
  const chatEnabled = agentConfig ? agentConfig.chat_enabled : true;
  const approvedCount = widgetSettings?.allowed_origins.length ?? 0;

  return (
    <Card
      id="web-chat-widget"
      data-testid="web-chat-widget-setup-card"
      className="space-y-6"
    >
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-start sm:justify-between gap-3">
        <div className="flex items-start gap-3">
          <div className="w-10 h-10 rounded-xl bg-cherry-soft text-cherry border border-border-soft flex items-center justify-center shrink-0">
            <ConversationsIcon className="w-5 h-5" />
          </div>
          <div className="space-y-1">
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-base font-semibold text-main-text">
                Web Chat &amp; Website Widget
              </h2>
              <Badge variant={chatEnabled ? "success" : "warning"}>
                {chatEnabled ? "Web Chat Active" : "Paused in AI Agents"}
              </Badge>
              <Badge variant="outline">
                {approvedCount} {approvedCount === 1 ? "Website" : "Websites"} Approved
              </Badge>
            </div>
            <p className="text-xs text-secondary-text">
              Share your instant customer chat link anywhere or embed the AI chat bubble onto{" "}
              <strong className="text-main-text">{businessName || "your website"}</strong>.
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {onOpenPreview && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={onOpenPreview}
              data-testid="web-chat-preview-button"
            >
              Preview Chat
            </Button>
          )}
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={isLoading}
            onClick={() => void handleManualRefresh()}
            aria-label="Refresh web chat settings"
          >
            <RefreshIcon className="w-4 h-4" />
          </Button>
        </div>
      </div>

      {/* Paused Warning Banner */}
      {!isLoading && agentConfig && !agentConfig.chat_enabled && (
        <div
          role="status"
          data-testid="web-chat-paused-warning"
          className="flex flex-col sm:flex-row sm:items-center justify-between gap-2.5 p-3.5 rounded-xl bg-status-warning/10 border border-status-warning/25 text-xs text-status-warning"
        >
          <span className="font-medium">
            Your Web Chat Agent is currently paused. Customers opening your link or widget will see a polite unavailable message until you turn it on.
          </span>
          <Link href="/agents" className="shrink-0 font-semibold underline">
            Enable in AI Agents →
          </Link>
        </div>
      )}

      {/* Alerts */}
      {apiError && (
        <div
          role="alert"
          data-testid="web-chat-setup-error"
          className="flex items-center gap-2.5 p-3 rounded-xl bg-status-error/10 border border-status-error/20 text-xs text-status-error"
        >
          <AlertCircleIcon className="w-4 h-4 shrink-0" />
          <span className="font-medium flex-1">{apiError}</span>
          <button
            type="button"
            onClick={() => setApiError(null)}
            className="text-status-error/70 hover:text-status-error p-0.5"
            aria-label="Dismiss error"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {successNotice && (
        <div
          role="status"
          data-testid="web-chat-setup-success"
          className="flex items-center gap-2.5 p-3 rounded-xl bg-status-success/10 border border-status-success/20 text-xs text-status-success"
        >
          <CheckCircleIcon className="w-4 h-4 shrink-0" />
          <span className="font-medium flex-1">{successNotice}</span>
          <button
            type="button"
            onClick={() => setSuccessNotice(null)}
            className="text-status-success/70 hover:text-status-success p-0.5"
            aria-label="Dismiss message"
          >
            <CloseIcon className="w-3.5 h-3.5" />
          </button>
        </div>
      )}

      {isLoading && !widgetSettings && (
        <div className="space-y-3 animate-pulse" aria-busy="true">
          <div className="h-24 rounded-xl bg-warm-ivory border border-border-main" />
          <div className="h-32 rounded-xl bg-warm-ivory border border-border-main" />
        </div>
      )}

      {widgetSettings && (
        <div className="space-y-6">
          {/* 1. Public Shareable Chat Link */}
          <section className="p-4 rounded-xl bg-warm-ivory border border-border-main space-y-3">
            <div className="space-y-1">
              <h3 className="text-sm font-semibold text-main-text">
                1. Public Shareable Chat Link
              </h3>
              <p className="text-xs text-secondary-text">
                Ready to share right away—no website required. Send this link on WhatsApp, Instagram bio, Facebook, or QR codes so customers can chat directly with your business assistant.
              </p>
            </div>

            <div className="flex flex-col sm:flex-row gap-2">
              <input
                type="text"
                readOnly
                value={publicChatUrl}
                aria-label="Public shareable chat link"
                data-testid="public-chat-link-input"
                onFocus={(e) => e.currentTarget.select()}
                className="flex-1 px-3 py-2 rounded-lg bg-white border border-border-main text-xs font-mono text-main-text focus:outline-none focus:ring-1 focus:ring-cherry"
              />
              <div className="flex items-center gap-2 shrink-0">
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  data-testid="copy-public-link-button"
                  onClick={() => void handleCopyText(publicChatUrl, "link")}
                >
                  {copiedTarget === "link" ? "Copied!" : "Copy Link"}
                </Button>
                <a
                  href={publicChatUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  data-testid="open-public-chat-link"
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-border-main bg-white text-xs font-medium text-main-text hover:border-cherry/50 hover:text-cherry transition"
                >
                  <span>Open</span>
                  <ExternalLinkIcon className="w-3.5 h-3.5" />
                </a>
              </div>
            </div>
          </section>

          {/* 2. Website Embed Code & Plain-English Instructions */}
          <section className="p-4 rounded-xl bg-warm-ivory border border-border-main space-y-3">
            <div className="space-y-1">
              <h3 className="text-sm font-semibold text-main-text">
                2. Embed Chat Bubble on Your Website
              </h3>
              <p className="text-xs text-secondary-text">
                Follow these three quick steps to add a floating chat bubble to WordPress, Shopify, Wix, or custom HTML sites:
              </p>
            </div>

            <ol className="list-decimal list-inside space-y-1 text-xs text-secondary-text pl-0.5">
              <li>Add your website address in <strong className="text-main-text">Approved Websites</strong> below.</li>
              <li>Copy the embed snippet.</li>
              <li>Paste it just before the closing <code className="px-1 py-0.5 rounded bg-white border border-border-soft font-mono text-[11px]">&lt;/body&gt;</code> tag on your website.</li>
            </ol>

            <div className="flex flex-col sm:flex-row sm:items-center gap-2">
              <pre
                data-testid="widget-embed-snippet"
                className="flex-1 p-3 rounded-lg bg-white border border-border-main text-[11px] font-mono text-main-text overflow-x-auto whitespace-nowrap"
              >
                {embedSnippet}
              </pre>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="shrink-0"
                data-testid="copy-embed-code-button"
                onClick={() => void handleCopyText(embedSnippet, "embed")}
              >
                {copiedTarget === "embed" ? "Copied!" : "Copy Embed Code"}
              </Button>
            </div>
          </section>

          {/* 3. Approved Websites (allowed_origins) */}
          <section className="p-4 rounded-xl bg-warm-ivory border border-border-main space-y-3">
            <div className="flex items-start justify-between gap-2 flex-wrap">
              <div className="space-y-1">
                <h3 className="text-sm font-semibold text-main-text">
                  3. Approved Websites for Embedding
                </h3>
                <p className="text-xs text-secondary-text">
                  Only websites listed here are allowed to load your embedded widget. Enter the main address only (for example <span className="font-mono text-main-text">https://yourbusiness.com</span>).
                </p>
              </div>
              <span className="text-[11px] font-mono text-muted-text">
                {widgetSettings.allowed_origins.length} / {MAX_ALLOWED_BUSINESS_ORIGINS}
              </span>
            </div>

            <form
              onSubmit={(e) => void handleAddOrigin(e)}
              className="flex flex-col sm:flex-row gap-2"
            >
              <input
                type="url"
                value={originDraft}
                onChange={(e) => {
                  setOriginDraft(e.target.value);
                  if (originError) setOriginError(null);
                }}
                placeholder="https://yourbusiness.com"
                aria-label="Website address to approve"
                data-testid="allowed-origin-input"
                disabled={isSavingOrigins}
                className="flex-1 px-3 py-2 rounded-lg bg-white border border-border-main text-xs text-main-text placeholder:text-muted-text focus:outline-none focus:ring-1 focus:ring-cherry disabled:opacity-50"
              />
              <Button
                type="submit"
                variant="primary"
                size="sm"
                disabled={isSavingOrigins}
                data-testid="add-origin-button"
                className="shrink-0"
              >
                <PlusIcon className="w-3.5 h-3.5 mr-1" />
                <span>{isSavingOrigins ? "Saving..." : "Add Website"}</span>
              </Button>
            </form>

            {originError && (
              <p
                role="alert"
                data-testid="origin-validation-error"
                className="text-xs text-status-error font-medium"
              >
                {originError}
              </p>
            )}

            {widgetSettings.allowed_origins.length === 0 ? (
              <div
                data-testid="allowed-origins-empty"
                className="p-3 rounded-lg bg-white border border-dashed border-border-main text-xs text-secondary-text"
              >
                No external websites approved yet. Your public shareable chat link still works right now, and adding a website above enables embedding on that domain.
              </div>
            ) : (
              <ul className="space-y-2" data-testid="allowed-origins-list">
                {widgetSettings.allowed_origins.map((origin) => (
                  <li
                    key={origin}
                    className="flex items-center justify-between gap-3 px-3 py-2 rounded-lg bg-white border border-border-main"
                  >
                    <span className="text-xs font-mono text-main-text truncate">
                      {origin}
                    </span>
                    <button
                      type="button"
                      disabled={isSavingOrigins}
                      onClick={() => void handleRemoveOrigin(origin)}
                      aria-label={`Remove ${origin}`}
                      className="inline-flex items-center gap-1 text-[11px] font-medium text-status-error hover:underline disabled:opacity-50 shrink-0"
                    >
                      <TrashIcon className="w-3.5 h-3.5" />
                      <span>Remove</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* 4. Greeting / Language Summary + Link Rotation */}
          <div className="pt-2 border-t border-border-soft flex flex-col lg:flex-row lg:items-center justify-between gap-4">
            <div className="space-y-1 min-w-0">
              <div className="flex items-center gap-1.5 text-xs font-semibold text-main-text">
                <SparklesIcon className="w-3.5 h-3.5 text-cherry" />
                <span>Greeting, Tone &amp; Language Settings</span>
              </div>
              <p className="text-xs text-secondary-text">
                Tone: <strong className="text-main-text">{getToneDisplayName(agentConfig?.tone)}</strong> · Languages:{" "}
                <strong className="text-main-text">
                  {formatLanguageSummary(agentConfig?.language_priority)}
                </strong>
                {agentConfig?.greeting ? ` · Greeting: “${agentConfig.greeting}”` : ""}
              </p>
            </div>

            <div className="flex items-center gap-2 flex-wrap shrink-0">
              <Link href="/agents">
                <Button type="button" variant="outline" size="sm">
                  Customize Greeting &amp; Tone
                </Button>
              </Link>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                data-testid="rotate-widget-id-button"
                onClick={() => setIsRotateDialogOpen(true)}
                className="text-status-error hover:bg-status-error/10"
              >
                Reset Public Link
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Rotate Confirmation Dialog */}
      {isRotateDialogOpen && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-black/40 backdrop-blur-[1px]"
          role="alertdialog"
          aria-modal="true"
          aria-labelledby="rotate-widget-dialog-title"
          data-testid="rotate-widget-dialog"
        >
          <div className="w-full max-w-md rounded-2xl bg-white border border-border-main shadow-2xl overflow-hidden">
            <header className="px-5 py-4 border-b border-border-main bg-warm-ivory flex items-center justify-between gap-3">
              <h3
                id="rotate-widget-dialog-title"
                className="text-sm font-semibold text-main-text"
              >
                Reset Public Chat Link &amp; Widget ID?
              </h3>
              <button
                type="button"
                disabled={isRotating}
                onClick={() => setIsRotateDialogOpen(false)}
                className="text-secondary-text hover:text-main-text p-1"
                aria-label="Cancel"
              >
                <CloseIcon className="w-4 h-4" />
              </button>
            </header>
            <div className="p-5 space-y-4 text-xs text-secondary-text leading-relaxed">
              <p>
                This creates a brand-new shareable chat link and website embed ID. Anyone visiting your previous link or websites still using the old embed snippet will stop working immediately until you update them.
              </p>
              <div className="flex items-center justify-end gap-2 pt-2">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={isRotating}
                  onClick={() => setIsRotateDialogOpen(false)}
                >
                  Keep Current Link
                </Button>
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={isRotating}
                  data-testid="confirm-rotate-widget-id"
                  onClick={() => void handleRotateWidgetId()}
                  className="bg-status-error hover:bg-status-error/90 text-white"
                >
                  {isRotating ? "Resetting..." : "Yes, Generate New Link"}
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </Card>
  );
}
