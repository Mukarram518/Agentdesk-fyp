"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import { ChatMessageItem } from "@/components/chat/ChatMessageItem";
import {
  AlertCircleIcon,
  ConversationsIcon,
  RefreshIcon,
  SendIcon,
  SparklesIcon,
  TrashIcon,
} from "@/components/ui/icons";
import { detectTextDirection } from "@/lib/chat/text-direction";
import { cn } from "@/lib/utils";
import { isValidWidgetUuid } from "@/lib/widget/csp";
import {
  createHostedPublicChatSession,
  PublicChatHttpError,
  sendHostedPublicChatMessage,
} from "@/lib/widget/public-chat-client";
import {
  generateClientMessageUuid,
  MAX_WIDGET_UI_MESSAGE_LENGTH,
  resolveWidgetLanguagePresentation,
} from "@/lib/widget/widget-chat-store";
import type { ChatUIMessage } from "@/types/chat";

export type PublicShareableChatStatus = "active" | "disabled" | "unavailable";

export interface PublicShareableChatShellProps {
  status: PublicShareableChatStatus;
  widgetId?: string | null;
  businessName?: string | null;
  greeting?: string | null;
  languagePriority?: string[];
  apiBaseUrl?: string;
}

interface FailedHostedRequest {
  requestId: string;
  message: string;
}

/**
 * Customer-facing standalone shareable web chat experience (`/chat/[widgetId]`).
 *
 * Security invariants:
 * - Operates in the isolated `(widget)` route group with zero dashboard cookies or AuthContext.
 * - Retains public session JWT and conversationId strictly in React closure/ref memory.
 * - Uses client-generated UUID request_id for idempotent message retries.
 */
export function PublicShareableChatShell({
  status,
  widgetId,
  businessName,
  greeting,
  languagePriority = ["en", "ur"],
  apiBaseUrl = "",
}: PublicShareableChatShellProps) {
  const validWidgetId = isValidWidgetUuid(widgetId)
    ? widgetId.trim().toLowerCase()
    : null;
  const safeBusinessName =
    typeof businessName === "string" && businessName.trim()
      ? businessName.trim()
      : "Chat Assistant";
  const safeGreeting =
    typeof greeting === "string" && greeting.trim() ? greeting.trim() : null;
  const resolvedApiBase = (
    apiBaseUrl ||
    process.env.NEXT_PUBLIC_API_URL ||
    "http://localhost:8000"
  ).replace(/\/+$/, "");

  const langPresentation = resolveWidgetLanguagePresentation(languagePriority);
  const displayGreeting = safeGreeting ?? langPresentation.defaultGreeting;
  const greetingDirection = detectTextDirection(displayGreeting);

  const [messages, setMessages] = useState<ChatUIMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [isSending, setIsSending] = useState(false);
  const [isInitializing, setIsInitializing] = useState(status === "active");
  const [isSessionReady, setIsSessionReady] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [validationError, setValidationError] = useState<string | null>(null);
  const [failedRequest, setFailedRequest] = useState<FailedHostedRequest | null>(null);

  const tokenRef = useRef<string | null>(null);
  const tokenExpiresAtRef = useRef<number>(0);
  const conversationIdRef = useRef<string | null>(null);
  const inFlightRef = useRef(false);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const ensureSessionToken = useCallback(
    async (forceRefresh = false): Promise<string> => {
      if (!validWidgetId) {
        throw new PublicChatHttpError("This chat link is unavailable.", 404);
      }

      const now = Date.now();
      if (
        !forceRefresh &&
        tokenRef.current &&
        tokenExpiresAtRef.current - now > 30_000
      ) {
        return tokenRef.current;
      }

      const session = await createHostedPublicChatSession({
        publicWidgetId: validWidgetId,
        previousToken: tokenRef.current,
      });
      tokenRef.current = session.token;
      const parsedExpiry = Date.parse(session.expires_at);
      tokenExpiresAtRef.current = Number.isNaN(parsedExpiry)
        ? now + 10 * 60_000
        : parsedExpiry;
      setIsSessionReady(true);
      return session.token;
    },
    [validWidgetId]
  );

  useEffect(() => {
    if (status !== "active" || !validWidgetId) {
      return;
    }

    let cancelled = false;
    void ensureSessionToken(false)
      .then(() => {
        if (!cancelled) {
          setIsInitializing(false);
          setErrorMessage(null);
        }
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setIsInitializing(false);
        setIsSessionReady(false);
        const msg =
          err instanceof PublicChatHttpError
            ? err.message
            : "Unable to connect to the chat assistant right now.";
        setErrorMessage(msg);
      });

    return () => {
      cancelled = true;
    };
  }, [status, validWidgetId, ensureSessionToken]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, isSending]);

  async function executeSend(text: string, existingRequestId?: string) {
      const cleaned = text.trim();
      if (!cleaned) return;
      if (cleaned.length > MAX_WIDGET_UI_MESSAGE_LENGTH) {
        setValidationError(
          `Message cannot exceed ${MAX_WIDGET_UI_MESSAGE_LENGTH} characters.`
        );
        return;
      }
      if (inFlightRef.current) return;

      inFlightRef.current = true;
      setIsSending(true);
      setErrorMessage(null);
      setValidationError(null);

      const requestId = existingRequestId ?? generateClientMessageUuid();

      if (!existingRequestId) {
        setDraft("");
        if (textareaRef.current) {
          textareaRef.current.style.height = "auto";
        }
        const userMessage: ChatUIMessage = {
          id: requestId,
          requestId,
          role: "user",
          content: cleaned,
          createdAt: new Date().toISOString(),
          status: "sending",
          direction: detectTextDirection(cleaned),
        };
        setMessages((prev) => [...prev, userMessage]);
      } else {
        setMessages((prev) =>
          prev.map((m) =>
            m.requestId === requestId ? { ...m, status: "sending", errorMessage: undefined } : m
          )
        );
      }

      try {
        let token = await ensureSessionToken(false);
        let reply;
        try {
          reply = await sendHostedPublicChatMessage({
            apiBaseUrl: resolvedApiBase,
            token,
            conversationId: conversationIdRef.current,
            message: cleaned,
            requestId,
          });
        } catch (firstErr) {
          if (firstErr instanceof PublicChatHttpError && firstErr.status === 401) {
            token = await ensureSessionToken(true);
            reply = await sendHostedPublicChatMessage({
              apiBaseUrl: resolvedApiBase,
              token,
              conversationId: conversationIdRef.current,
              message: cleaned,
              requestId,
            });
          } else {
            throw firstErr;
          }
        }

        conversationIdRef.current = reply.conversation_id;
        setFailedRequest(null);

        const assistantMsg: ChatUIMessage = {
          id: reply.message.id,
          role: "assistant",
          content: reply.message.content,
          createdAt: reply.message.created_at,
          status: "sent",
          direction: detectTextDirection(reply.message.content),
        };

        setMessages((prev) =>
          prev
            .map(
              (m): ChatUIMessage =>
                m.requestId === requestId
                  ? { ...m, status: "sent", errorMessage: undefined }
                  : m
            )
            .concat(assistantMsg)
        );
      } catch (err) {
        const msg =
          err instanceof PublicChatHttpError
            ? err.message
            : "We could not reach the assistant right now. Please try again.";
        setErrorMessage(msg);
        setFailedRequest({ requestId, message: cleaned });
        setMessages((prev) =>
          prev.map((m) =>
            m.requestId === requestId ? { ...m, status: "error", errorMessage: msg } : m
          )
        );
      } finally {
        inFlightRef.current = false;
        setIsSending(false);
        textareaRef.current?.focus();
      }
  }

  const handleClear = () => {
    if (isSending) return;
    conversationIdRef.current = null;
    setMessages([]);
    setFailedRequest(null);
    setErrorMessage(null);
    setValidationError(null);
  };

  if (status === "unavailable" || !validWidgetId) {
    return (
      <main
        data-testid="public-chat-unavailable"
        className="min-h-screen w-full flex items-center justify-center p-4 bg-warm-ivory text-main-text"
      >
        <div className="w-full max-w-md rounded-2xl border border-border-main bg-white p-7 text-center shadow-sm space-y-3">
          <div className="mx-auto w-12 h-12 rounded-2xl bg-status-error/10 border border-status-error/20 flex items-center justify-center text-status-error">
            <AlertCircleIcon className="w-6 h-6" />
          </div>
          <h1 className="text-lg font-semibold text-main-text">
            Chat Link Unavailable
          </h1>
          <p className="text-xs sm:text-sm text-secondary-text leading-relaxed">
            This public chat link is not active or could not be found. Please check the link with the business you are trying to reach.
          </p>
        </div>
      </main>
    );
  }

  if (status === "disabled") {
    return (
      <main
        data-testid="public-chat-disabled"
        className="min-h-screen w-full flex items-center justify-center p-4 bg-warm-ivory text-main-text"
      >
        <div className="w-full max-w-md rounded-2xl border border-border-main bg-white p-7 text-center shadow-sm space-y-3">
          <div className="mx-auto w-12 h-12 rounded-2xl bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry">
            <ConversationsIcon className="w-6 h-6" />
          </div>
          <h1 className="text-lg font-semibold text-main-text truncate">
            {safeBusinessName}
          </h1>
          <p className="text-xs sm:text-sm text-secondary-text leading-relaxed">
            Web chat is currently paused for this business assistant. Please try again later or reach out to {safeBusinessName} directly.
          </p>
        </div>
      </main>
    );
  }

  const draftDirection = draft.trim()
    ? detectTextDirection(draft)
    : langPresentation.isUrduPrimary
      ? "rtl"
      : "ltr";
  const isOverLimit = draft.length > MAX_WIDGET_UI_MESSAGE_LENGTH;
  const canSubmit =
    !isInitializing && !isSending && draft.trim().length > 0 && !isOverLimit;

  return (
    <main
      data-testid="public-chat-shell"
      className="min-h-screen w-full bg-warm-ivory flex flex-col items-center justify-center sm:p-4 md:p-6"
    >
      <div className="w-full max-w-2xl h-dvh sm:h-[min(860px,calc(100dvh-3rem))] bg-white sm:rounded-2xl sm:border sm:border-border-main sm:shadow-sm flex flex-col overflow-hidden">
        {/* Header */}
        <header className="px-4 sm:px-5 py-3.5 border-b border-border-main bg-white flex items-center justify-between gap-3 shrink-0">
          <div className="flex items-center gap-3 min-w-0">
            <div
              className="w-9 h-9 rounded-xl bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry shrink-0"
              aria-hidden="true"
            >
              <SparklesIcon className="w-4 h-4" />
            </div>
            <div className="min-w-0">
              <h1 className="text-sm sm:text-base font-semibold text-main-text truncate">
                {safeBusinessName}
              </h1>
              <div className="flex items-center gap-2 text-[11px]">
                <span
                  className={cn(
                    "inline-flex items-center gap-1.5 font-medium",
                    isSending
                      ? "text-cherry"
                      : isInitializing
                        ? "text-secondary-text"
                        : errorMessage && !isSessionReady
                          ? "text-status-error"
                          : "text-status-success"
                  )}
                >
                  <span
                    className={cn(
                      "w-1.5 h-1.5 rounded-full",
                      isSending
                        ? "bg-cherry animate-pulse"
                        : isInitializing
                          ? "bg-muted-text animate-pulse"
                          : errorMessage && !isSessionReady
                            ? "bg-status-error"
                            : "bg-status-success"
                    )}
                  />
                  <span>
                    {isSending
                      ? "Thinking..."
                      : isInitializing
                        ? "Connecting..."
                        : errorMessage && !isSessionReady
                          ? "Connection issue"
                          : "Online"}
                  </span>
                </span>
                <span className="text-muted-text font-mono uppercase text-[10px]">
                  {langPresentation.orderedLanguages.join(" / ")}
                </span>
              </div>
            </div>
          </div>

          <button
            type="button"
            onClick={handleClear}
            disabled={isSending || messages.length === 0}
            aria-label="Start new conversation"
            data-testid="public-chat-clear"
            className="p-2 rounded-lg text-secondary-text hover:text-main-text hover:bg-warm-ivory transition disabled:opacity-40 disabled:cursor-not-allowed"
            title="Start new conversation"
          >
            <TrashIcon className="w-4 h-4" />
          </button>
        </header>

        {/* Message List */}
        <div
          role="log"
          aria-live="polite"
          data-testid="public-chat-messages"
          className="flex-1 min-h-0 overflow-y-auto p-4 sm:p-5 space-y-3.5 bg-sidebar-bg/45"
        >
          {/* Business Greeting */}
          <div className="flex gap-2.5 max-w-[90%] mr-auto">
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
                "px-4 py-2.5 rounded-2xl rounded-bl-xs bg-white border border-border-main text-xs sm:text-sm text-main-text leading-relaxed shadow-2xs whitespace-pre-wrap break-words",
                greetingDirection === "rtl" ? "text-right" : "text-left"
              )}
            >
              {displayGreeting}
            </div>
          </div>

          {/* Starter Prompts */}
          {messages.length === 0 && (
            <div className="pt-1 space-y-2" data-testid="public-chat-starters">
              <p className="text-[11px] font-medium text-muted-text px-1">
                {langPresentation.isUrduPrimary
                  ? "شروع کرنے کے لیے سوال منتخب کریں:"
                  : "Suggested questions:"}
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                {langPresentation.starterPrompts.slice(0, 4).map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    dir={item.direction}
                    disabled={isInitializing || isSending}
                    onClick={() => void executeSend(item.prompt)}
                    className={cn(
                      "px-3.5 py-2.5 rounded-xl bg-white hover:bg-cherry-soft/60 border border-border-main hover:border-cherry/40 text-xs text-main-text transition shadow-2xs disabled:opacity-50 disabled:cursor-not-allowed",
                      item.direction === "rtl" ? "text-right" : "text-left"
                    )}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>
          )}

          {messages.map((msg) => (
            <ChatMessageItem key={msg.id || msg.requestId} message={msg} />
          ))}

          {isSending && (
            <div
              className="flex items-center gap-2 mr-auto"
              role="status"
              aria-label="Assistant is typing"
            >
              <div
                className="w-7 h-7 rounded-lg bg-cherry-soft border border-border-soft flex items-center justify-center text-cherry shrink-0"
                aria-hidden="true"
              >
                <SparklesIcon className="w-3.5 h-3.5" />
              </div>
              <div className="px-3.5 py-2.5 rounded-2xl rounded-bl-xs bg-white border border-border-main flex items-center gap-1.5 shadow-2xs">
                <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce [animation-delay:-0.3s]" />
                <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce [animation-delay:-0.15s]" />
                <span className="w-1.5 h-1.5 rounded-full bg-cherry animate-bounce" />
              </div>
            </div>
          )}

          {(validationError || errorMessage) && (
            <div
              role="alert"
              data-testid="public-chat-error"
              className="p-3 rounded-xl bg-status-error/10 border border-status-error/25 flex items-center justify-between gap-2.5 text-xs text-status-error"
            >
              <span className="font-medium break-words min-w-0 flex-1">
                {validationError || errorMessage}
              </span>
              {failedRequest && (
                <button
                  type="button"
                  data-testid="public-chat-retry"
                  onClick={() =>
                    void executeSend(failedRequest.message, failedRequest.requestId)
                  }
                  disabled={isSending}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-white border border-status-error/30 text-status-error font-semibold hover:bg-status-error/5 shrink-0"
                >
                  <RefreshIcon className="w-3 h-3" />
                  <span>Retry</span>
                </button>
              )}
            </div>
          )}

          <div ref={messagesEndRef} />
        </div>

        {/* Composer */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void executeSend(draft);
          }}
          className="p-3.5 sm:p-4 border-t border-border-main bg-white shrink-0"
        >
          <div className="flex items-end gap-2 p-1.5 rounded-2xl bg-warm-ivory border border-border-main focus-within:border-cherry focus-within:ring-1 focus-within:ring-cherry transition">
            <textarea
              ref={textareaRef}
              rows={1}
              dir={draftDirection}
              disabled={isInitializing || isSending}
              value={draft}
              onChange={(e) => {
                const nextVal = e.target.value;
                if (nextVal.length <= MAX_WIDGET_UI_MESSAGE_LENGTH + 50) {
                  setDraft(nextVal);
                  setValidationError(
                    nextVal.length > MAX_WIDGET_UI_MESSAGE_LENGTH
                      ? `Message cannot exceed ${MAX_WIDGET_UI_MESSAGE_LENGTH} characters.`
                      : null
                  );
                  e.target.style.height = "auto";
                  e.target.style.height = `${Math.min(e.target.scrollHeight, 128)}px`;
                }
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  void executeSend(draft);
                }
              }}
              placeholder={
                langPresentation.isUrduPrimary
                  ? "انگریزی یا اردو میں اپنا پیغام لکھیں..."
                  : "Type your message in English or Urdu... (Enter to send)"
              }
              aria-label="Customer chat message input"
              data-testid="public-chat-input"
              className={cn(
                "flex-1 px-3 py-2 text-xs sm:text-sm text-main-text placeholder:text-muted-text bg-transparent resize-none max-h-32 overflow-y-auto focus:outline-none disabled:opacity-50",
                draftDirection === "rtl" ? "text-right" : "text-left"
              )}
            />
            <button
              type="submit"
              disabled={!canSubmit}
              aria-label="Send message"
              data-testid="public-chat-send"
              className={cn(
                "w-9 h-9 rounded-xl flex items-center justify-center shrink-0 transition",
                canSubmit
                  ? "bg-cherry text-white hover:bg-cherry-hover shadow-xs"
                  : "bg-border-main/60 text-muted-text cursor-not-allowed"
              )}
            >
              <SendIcon className="w-4 h-4" />
            </button>
          </div>

          <div className="mt-1.5 px-1 flex items-center justify-between text-[10px] text-muted-text">
            <span>Enter to send · Shift + Enter for new line</span>
            <span className={cn("font-mono", isOverLimit && "text-status-error font-semibold")}>
              {draft.length} / {MAX_WIDGET_UI_MESSAGE_LENGTH}
            </span>
          </div>
        </form>
      </div>
    </main>
  );
}
