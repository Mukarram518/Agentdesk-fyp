"use client";

import React, { useEffect, useRef } from "react";
import { ChatMessageItem } from "@/components/chat/ChatMessageItem";
import {
  CloseIcon,
  ConversationsIcon,
  RefreshIcon,
  SendIcon,
  SparklesIcon,
  TrashIcon,
} from "@/components/ui/icons";
import { detectTextDirection } from "@/lib/chat/text-direction";
import { cn } from "@/lib/utils";
import {
  isValidWidgetUuid,
  normalizeWidgetOrigin,
} from "@/lib/widget/csp";
import {
  MAX_WIDGET_UI_MESSAGE_LENGTH,
  resolveWidgetLanguagePresentation,
  useWidgetChat,
} from "@/lib/widget/widget-chat-store";

export { isValidWidgetUuid };

/**
 * Sanitizes an origin string strictly for safe client-side shape validation.
 * Never treats raw query strings as an authorized parent origin without server verification.
 */
export function sanitizeParentOriginHint(value: unknown): string | null {
  return normalizeWidgetOrigin(value);
}

export interface PublicWidgetEmbedShellProps {
  widgetId?: string | null;
  verifiedParentOrigin?: string | null;
  businessName?: string | null;
  greeting?: string | null;
  languagePriority?: string[];
  chatEnabled?: boolean;
}

/**
 * Isolated customer-facing hosted chat UI for `/widget/embed` (Step 7B.4).
 *
 * Security & Architecture invariants:
 * - Accepts verified business metadata and `verifiedParentOrigin` exclusively from Server Component props.
 * - Executes zero backend API calls, delegates all cross-frame messaging strictly through `useWidgetBridge()`, and holds zero JWTs.
 * - Communicates solely through `useWidgetChat()` -> `useWidgetBridge()` typed events.
 * - Renders all customer and assistant text safely via JSX text nodes (never raw HTML injection).
 */
export function PublicWidgetEmbedShell({
  widgetId,
  verifiedParentOrigin,
  businessName,
  greeting,
  languagePriority = ["en", "ur"],
  chatEnabled = true,
}: PublicWidgetEmbedShellProps) {
  const validWidgetId = isValidWidgetUuid(widgetId)
    ? widgetId.trim().toLowerCase()
    : null;
  const normalizedVerifiedOrigin = normalizeWidgetOrigin(verifiedParentOrigin);

  const safeBusinessName =
    typeof businessName === "string" && businessName.trim()
      ? businessName.trim()
      : "Chat Assistant";
  const safeGreeting =
    typeof greeting === "string" && greeting.trim() ? greeting.trim() : null;
  const safeLanguages = Array.isArray(languagePriority)
    ? languagePriority.join(",")
    : "";

  const langPresentation = resolveWidgetLanguagePresentation(languagePriority);
  const displayGreeting = safeGreeting ?? langPresentation.defaultGreeting;
  const greetingDirection = detectTextDirection(displayGreeting);

  const chat = useWidgetChat({
    widgetId: validWidgetId,
    verifiedParentOrigin: normalizedVerifiedOrigin,
    chatEnabled,
  });

  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const userScrolledUpRef = useRef(false);

  const draftDirection = chat.draft.trim()
    ? detectTextDirection(chat.draft)
    : langPresentation.isUrduPrimary
      ? "rtl"
      : "ltr";

  const isOverLimit = chat.draft.length > MAX_WIDGET_UI_MESSAGE_LENGTH;
  const canSubmit =
    chat.bridge.isInitialized &&
    !chat.isSending &&
    chat.draft.trim().length > 0 &&
    !isOverLimit;

  useEffect(() => {
    if (
      chat.bridge.isInitialized &&
      chat.bridge.isOpen &&
      typeof document !== "undefined" &&
      document.hasFocus()
    ) {
      textareaRef.current?.focus();
    }
  }, [chat.bridge.isInitialized, chat.bridge.isOpen]);

  useEffect(() => {
    if (!userScrolledUpRef.current && messagesEndRef.current) {
      const prefersReducedMotion =
        typeof window !== "undefined" &&
        typeof window.matchMedia === "function" &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (typeof messagesEndRef.current.scrollIntoView === "function") {
        messagesEndRef.current.scrollIntoView({
          behavior: prefersReducedMotion ? "auto" : "smooth",
        });
      }
    }
  }, [chat.messages, chat.isSending]);

  const handleViewportScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - (el.scrollTop + el.clientHeight);
    userScrolledUpRef.current = distanceFromBottom > 100;
  };

  const resetTextareaHeight = () => {
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  };

  const handleFormSubmit = () => {
    if (!canSubmit) {
      return;
    }
    const ok = chat.submitMessage();
    if (ok) {
      resetTextareaHeight();
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleFormSubmit();
    }
  };

  const handleTextareaChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const nextVal = e.target.value;
    if (nextVal.length <= MAX_WIDGET_UI_MESSAGE_LENGTH + 50) {
      chat.setDraft(nextVal);
      e.target.style.height = "auto";
      e.target.style.height = `${Math.min(e.target.scrollHeight, 120)}px`;
    }
  };

  // Fail closed when parent origin or widget ID is unverified
  if (!validWidgetId || !normalizedVerifiedOrigin) {
    return (
      <main
        data-testid="widget-embed-unavailable"
        data-verified-origin="false"
        data-bridge-status={chat.bridge.bridgeStatus}
        className="flex-1 w-full min-h-screen flex items-center justify-center p-4 bg-transparent"
      >
        <div className="w-full max-w-sm rounded-2xl border border-border-main bg-white p-5 text-center shadow-xs">
          <p className="text-sm font-semibold text-main-text">
            Chat Widget Unavailable
          </p>
          <p className="mt-1.5 text-xs text-secondary-text">
            This chat widget could not be initialized for this website.
          </p>
        </div>
      </main>
    );
  }

  // Dedicated customer-safe disabled state when verified context has chatEnabled=false
  if (chatEnabled === false) {
    return (
      <main
        data-testid="widget-embed-disabled"
        data-verified-origin="true"
        data-chat-enabled="false"
        data-bridge-status={chat.bridge.bridgeStatus}
        className="flex-1 w-full min-h-screen flex items-center justify-center p-4 bg-white overflow-x-hidden"
      >
        <div className="w-full max-w-sm rounded-2xl border border-border-main bg-white p-5 text-center shadow-xs">
          <div className="mx-auto mb-3 w-10 h-10 rounded-xl bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry">
            <ConversationsIcon className="w-5 h-5" />
          </div>
          <h1 className="text-sm font-semibold text-main-text truncate">
            {safeBusinessName}
          </h1>
          <p className="mt-1.5 text-xs text-secondary-text leading-relaxed">
            Web chat is currently disabled for this assistant. Please try again later.
          </p>
        </div>
      </main>
    );
  }

  const statusText = chat.isSending
    ? "Thinking..."
    : !chat.bridge.isInitialized
      ? "Connecting..."
      : chat.activeError
        ? "Attention needed"
        : "Online";

  const statusDotClass = chat.isSending
    ? "bg-cherry animate-pulse motion-reduce:animate-none"
    : !chat.bridge.isInitialized
      ? "bg-muted-text animate-pulse motion-reduce:animate-none"
      : chat.activeError
        ? "bg-status-error"
        : "bg-status-success";

  const statusLabelClass = chat.isSending
    ? "text-cherry"
    : !chat.bridge.isInitialized
      ? "text-secondary-text"
      : chat.activeError
        ? "text-status-error"
        : "text-status-success";

  return (
    <main
      data-testid="widget-embed-shell"
      data-verified-origin="true"
      data-bridge-status={chat.bridge.bridgeStatus}
      data-panel-open={String(chat.bridge.isOpen)}
      data-language-priority={safeLanguages}
      className="flex-1 w-full h-dvh min-h-0 max-w-full flex flex-col bg-white text-main-text overflow-x-hidden"
    >
      {/* Top Business Header */}
      <header
        data-testid="widget-chat-header"
        className="px-4 py-3 border-b border-border-main bg-white flex items-center justify-between gap-2 shrink-0 min-w-0"
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <div
            className="w-8 h-8 rounded-xl bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry shrink-0"
            aria-hidden="true"
          >
            <SparklesIcon className="w-4 h-4" />
          </div>
          <div className="min-w-0">
            <h1 className="text-sm font-semibold text-main-text truncate leading-tight">
              {safeBusinessName}
            </h1>
            <div className="mt-0.5 flex items-center gap-2">
              <span
                className={cn(
                  "inline-flex items-center gap-1.5 text-[11px] font-medium",
                  statusLabelClass
                )}
              >
                <span className={cn("w-1.5 h-1.5 rounded-full", statusDotClass)} />
                <span>{statusText}</span>
              </span>
              <span
                className="text-[10px] font-mono text-muted-text uppercase"
                aria-label={`Supported languages: ${langPresentation.orderedLanguages.join(" and ")}`}
              >
                {langPresentation.orderedLanguages.join(" / ")}
              </span>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            data-testid="widget-clear-button"
            onClick={chat.clearConversation}
            disabled={
              !chat.bridge.isInitialized ||
              chat.isSending ||
              (chat.messages.length === 0 && !chat.activeError)
            }
            title="Start new conversation"
            aria-label="Start new conversation"
            className="p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <TrashIcon className="w-4 h-4" />
          </button>

          <button
            type="button"
            data-testid="widget-close-button"
            onClick={() => chat.requestClose()}
            disabled={!chat.bridge.isInitialized}
            title="Close chat window"
            aria-label="Close chat window"
            className="p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-cherry-soft transition motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <CloseIcon className="w-4 h-4" />
          </button>
        </div>
      </header>

      {/* Scrollable Conversation Area */}
      <div
        ref={scrollContainerRef}
        onScroll={handleViewportScroll}
        role="log"
        aria-live="polite"
        aria-relevant="additions text"
        aria-label="Conversation messages"
        data-testid="widget-message-list"
        className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden p-3.5 sm:p-4 space-y-3 bg-sidebar-bg/45"
      >
        {/* Business Greeting Bubble */}
        <div
          data-testid="widget-greeting-card"
          className="flex gap-2.5 max-w-[90%] mr-auto flex-row"
        >
          <div
            className="w-7 h-7 rounded-lg bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry shrink-0 mt-0.5 shadow-2xs"
            aria-hidden="true"
          >
            <SparklesIcon className="w-3.5 h-3.5" />
          </div>
          <div
            dir={greetingDirection}
            style={{ unicodeBidi: "plaintext" }}
            className={cn(
              "px-3.5 py-2.5 rounded-2xl rounded-bl-xs bg-white border border-border-main text-xs sm:text-sm text-main-text leading-relaxed shadow-2xs whitespace-pre-wrap break-words",
              greetingDirection === "rtl" ? "text-right" : "text-left"
            )}
          >
            {displayGreeting}
          </div>
        </div>

        {/* Starter Prompts when conversation is empty */}
        {chat.messages.length === 0 && (
          <div
            data-testid="widget-starter-prompts"
            className="pt-1 space-y-1.5"
          >
            <p className="text-[11px] font-medium text-muted-text px-1">
              {langPresentation.isUrduPrimary
                ? "شروع کرنے کے لیے سوال منتخب کریں:"
                : "Suggested questions:"}
            </p>
            <div className="flex flex-col gap-1.5">
              {langPresentation.starterPrompts.slice(0, 3).map((item) => (
                <button
                  key={item.id}
                  type="button"
                  dir={item.direction}
                  disabled={!chat.bridge.isInitialized || chat.isSending}
                  onClick={() => chat.submitMessage(item.prompt)}
                  className={cn(
                    "w-full px-3 py-2 text-xs text-main-text bg-white hover:bg-cherry-soft/60 border border-border-main hover:border-cherry/40 rounded-xl transition motion-reduce:transition-none shadow-2xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-between gap-2",
                    item.direction === "rtl" ? "text-right" : "text-left"
                  )}
                >
                  <span className="min-w-0 flex-1 break-words">{item.label}</span>
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Active Turn Messages */}
        {chat.messages.map((msg) => (
          <ChatMessageItem key={msg.id || msg.requestId} message={msg} />
        ))}

        {/* Typing Indicator */}
        {chat.isSending && (
          <div
            className="flex items-center gap-2 mr-auto"
            role="status"
            aria-label="Assistant is typing"
            data-testid="assistant-typing-indicator"
          >
            <div
              className="w-7 h-7 rounded-lg bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry shrink-0 shadow-2xs"
              aria-hidden="true"
            >
              <SparklesIcon className="w-3.5 h-3.5" />
            </div>
            <div className="px-3.5 py-2.5 rounded-2xl rounded-bl-xs bg-white border border-border-main flex items-center gap-1.5 shadow-2xs">
              <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce motion-reduce:animate-none [animation-delay:-0.3s]" />
              <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce motion-reduce:animate-none [animation-delay:-0.15s]" />
              <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce motion-reduce:animate-none" />
            </div>
          </div>
        )}

        {/* Sanitized Error & Retry Alert */}
        {(chat.validationError || chat.activeError) && (
          <div
            role="alert"
            data-testid="widget-error-banner"
            className="p-3 rounded-xl bg-status-error/10 border border-status-error/25 flex items-center justify-between gap-2.5 text-xs text-status-error"
          >
            <span className="font-medium break-words min-w-0 flex-1">
              {chat.validationError || chat.activeError?.message}
            </span>
            {chat.canRetry && (
              <button
                type="button"
                data-testid="widget-retry-button"
                onClick={() => chat.retryMessage()}
                disabled={chat.isSending || !chat.bridge.isInitialized}
                aria-label="Retry failed message"
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-white border border-status-error/35 text-status-error font-medium hover:bg-status-error/10 transition motion-reduce:transition-none shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry disabled:opacity-50"
              >
                <RefreshIcon className="w-3.5 h-3.5" />
                <span>Retry</span>
              </button>
            )}
          </div>
        )}

        <div ref={messagesEndRef} aria-hidden="true" />
      </div>

      {/* Screen-Reader Live Announcement Region */}
      <div
        className="sr-only"
        aria-live="polite"
        aria-atomic="true"
        data-testid="widget-live-region"
      >
        {chat.announcementText}
      </div>

      {/* Message Input Composer (button-driven rather than native form submit for sandboxed iframe compatibility) */}
      <div
        role="region"
        aria-label="Message composer"
        data-testid="widget-chat-form"
        className="p-3 border-t border-border-main bg-white shrink-0"
      >
        <label htmlFor="widget-chat-input" className="sr-only">
          Type your message
        </label>
        <div className="flex items-end gap-2 p-1.5 rounded-2xl bg-sidebar-bg/60 border border-border-main focus-within:border-cherry focus-within:ring-2 focus-within:ring-cherry/25 transition motion-reduce:transition-none">
          <textarea
            ref={textareaRef}
            id="widget-chat-input"
            data-testid="widget-chat-input"
            rows={1}
            dir={draftDirection}
            style={{ unicodeBidi: "plaintext" }}
            disabled={!chat.bridge.isInitialized || chat.isSending}
            value={chat.draft}
            onChange={handleTextareaChange}
            onKeyDown={handleKeyDown}
            placeholder={
              langPresentation.isUrduPrimary
                ? "اردو یا انگریزی میں پیغام لکھیں..."
                : "Type a message in English or Urdu..."
            }
            aria-label="Type your message"
            className={cn(
              "flex-1 min-w-0 px-2.5 py-2 text-xs sm:text-sm text-main-text placeholder:text-muted-text bg-transparent resize-none max-h-28 overflow-y-auto focus:outline-none disabled:opacity-50",
              draftDirection === "rtl" ? "text-right" : "text-left"
            )}
          />

          <button
            type="button"
            onClick={handleFormSubmit}
            data-testid="widget-send-button"
            disabled={!canSubmit}
            title="Send message"
            aria-label="Send message"
            className="p-2.5 rounded-xl bg-cherry text-white hover:bg-cherry-hover disabled:opacity-40 disabled:cursor-not-allowed transition motion-reduce:transition-none shadow-2xs shrink-0 flex items-center justify-center focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cherry focus-visible:ring-offset-1"
          >
            {chat.isSending ? (
              <span
                className="w-4 h-4 border-2 border-white border-t-transparent rounded-full animate-spin motion-reduce:animate-none"
                aria-hidden="true"
              />
            ) : (
              <SendIcon className="w-4 h-4" />
            )}
          </button>
        </div>

        <div className="mt-1 px-1.5 flex items-center justify-between gap-2 text-[10px] text-muted-text">
          <span>
            {chat.bridge.isInitialized
              ? "Enter to send · Shift+Enter for new line"
              : "Connecting secure chat window..."}
          </span>
          {chat.draft.length >= 1500 && (
            <span
              className={cn(
                "font-mono",
                isOverLimit ? "text-status-error font-semibold" : "text-muted-text"
              )}
            >
              {chat.draft.length} / {MAX_WIDGET_UI_MESSAGE_LENGTH}
            </span>
          )}
        </div>
      </div>
    </main>
  );
}
