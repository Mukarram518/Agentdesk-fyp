"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { detectTextDirection } from "@/lib/chat/text-direction";
import {
  type ParentChatErrorPayload,
  type ParentChatReplyPayload,
  validateWidgetMessage,
} from "@/lib/widget/bridge-protocol";
import {
  type UseWidgetBridgeReturn,
  useWidgetBridge,
} from "@/lib/widget/use-widget-bridge";
import type { ChatUIMessage, TextDirection } from "@/types/chat";

export const MAX_WIDGET_UI_MESSAGE_LENGTH = 2000;

export interface WidgetStarterPrompt {
  id: string;
  language: "en" | "ur";
  direction: TextDirection;
  label: string;
  prompt: string;
}

export interface WidgetLanguagePresentation {
  orderedLanguages: Array<"en" | "ur">;
  primaryLanguage: "en" | "ur";
  isUrduPrimary: boolean;
  defaultGreeting: string;
  starterPrompts: WidgetStarterPrompt[];
}

const ENGLISH_STARTER_PROMPTS: WidgetStarterPrompt[] = [
  {
    id: "en-services",
    language: "en",
    direction: "ltr",
    label: "What services do you offer?",
    prompt: "What services do you offer?",
  },
  {
    id: "en-hours",
    language: "en",
    direction: "ltr",
    label: "What are your business hours?",
    prompt: "What are your business hours?",
  },
];

const URDU_STARTER_PROMPTS: WidgetStarterPrompt[] = [
  {
    id: "ur-services",
    language: "ur",
    direction: "rtl",
    label: "آپ کون سی خدمات فراہم کرتے ہیں؟",
    prompt: "آپ کون سی خدمات فراہم کرتے ہیں؟",
  },
  {
    id: "ur-appointment",
    language: "ur",
    direction: "rtl",
    label: "اپوائنٹمنٹ کیسے بک کی جا سکتی ہے؟",
    prompt: "اپوائنٹمنٹ کیسے بک کی جا سکتی ہے؟",
  },
];

/**
 * Resolves language presentation preferences from the server-verified `languagePriority` array.
 */
export function resolveWidgetLanguagePresentation(
  languagePriority?: string[] | null
): WidgetLanguagePresentation {
  const ordered: Array<"en" | "ur"> = [];
  if (Array.isArray(languagePriority)) {
    for (const rawLang of languagePriority) {
      if (typeof rawLang !== "string") continue;
      const norm = rawLang.trim().toLowerCase();
      if ((norm === "en" || norm === "ur") && !ordered.includes(norm)) {
        ordered.push(norm);
      }
    }
  }
  if (!ordered.includes("en")) ordered.push("en");
  if (!ordered.includes("ur")) ordered.push("ur");

  const primaryLanguage = ordered[0] ?? "en";
  const isUrduPrimary = primaryLanguage === "ur";

  const starterPrompts = isUrduPrimary
    ? [...URDU_STARTER_PROMPTS, ...ENGLISH_STARTER_PROMPTS]
    : [...ENGLISH_STARTER_PROMPTS, ...URDU_STARTER_PROMPTS];

  const defaultGreeting = isUrduPrimary
    ? "السلام علیکم! آج ہم آپ کی کس طرح مدد کر سکتے ہیں؟"
    : "Hello! How can we help you today?";

  return {
    orderedLanguages: ordered,
    primaryLanguage,
    isUrduPrimary,
    defaultGreeting,
    starterPrompts,
  };
}

/**
 * Generates a cryptographically strong RFC 4122 v4 UUID using the browser Web Crypto API.
 */
export function generateClientMessageUuid(): string {
  const cryptoObj = globalThis.crypto;
  if (!cryptoObj) {
    throw new Error("Web Crypto API is required to generate message identifiers.");
  }
  if (typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID().toLowerCase();
  }
  if (typeof cryptoObj.getRandomValues === "function") {
    const bytes = new Uint8Array(16);
    cryptoObj.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  throw new Error("Web Crypto CSPRNG is unavailable.");
}

export interface FailedWidgetUiRequest {
  clientMessageId: string;
  message: string;
}

export interface WidgetChatUiState {
  messages: ChatUIMessage[];
  draft: string;
  pendingClientMessageId: string | null;
  failedRequest: FailedWidgetUiRequest | null;
  activeError: ParentChatErrorPayload | null;
  validationError: string | null;
  hasUnreadReply: boolean;
  announcementText: string;
}

export interface WidgetChatBridgeAdapter {
  isInitialized: () => boolean;
  isOpen: () => boolean;
  sendMessage: (clientMessageId: string, message: string) => boolean;
  retryRequest: (clientMessageId: string) => boolean;
  clearConversation: () => boolean;
}

export interface WidgetChatStore {
  getSnapshot: () => WidgetChatUiState;
  getServerSnapshot: () => WidgetChatUiState;
  subscribe: (listener: () => void) => () => void;
  setBridgeAdapter: (adapter: WidgetChatBridgeAdapter) => void;
  setDraft: (value: string) => void;
  submitMessage: (explicitText?: string) => boolean;
  retryMessage: (clientMessageId?: string) => boolean;
  clearConversation: () => void;
  handleBridgeReply: (reply: ParentChatReplyPayload) => void;
  handleBridgeError: (error: ParentChatErrorPayload) => void;
  syncBridgeState: (params: { isInitialized: boolean; isOpen: boolean }) => void;
}

const INITIAL_UI_STATE: WidgetChatUiState = Object.freeze({
  messages: Object.freeze([]) as unknown as ChatUIMessage[],
  draft: "",
  pendingClientMessageId: null,
  failedRequest: null,
  activeError: null,
  validationError: null,
  hasUnreadReply: false,
  announcementText: "",
});

/**
 * Pure presentation-state store for the hosted iframe chat UI.
 *
 * Security & architecture invariants:
 * - Zero direct backend `fetch`, zero JWT storage, and zero `conversationId` ownership.
 * - Communicates exclusively via the injected typed `WidgetChatBridgeAdapter`.
 * - Strictly correlates incoming replies/errors against active `clientMessageId`.
 * - Preserves exact original `clientMessageId` across manual retries.
 */
export function createWidgetChatStore(options: {
  bridge: WidgetChatBridgeAdapter;
  generateId?: () => string;
  nowIso?: () => string;
}): WidgetChatStore {
  let bridge = options.bridge;
  const generateId = options.generateId ?? generateClientMessageUuid;
  const nowIso = options.nowIso ?? (() => new Date().toISOString());

  let state: WidgetChatUiState = INITIAL_UI_STATE;
  const listeners = new Set<() => void>();

  const notify = () => {
    for (const listener of listeners) {
      listener();
    }
  };

  const setState = (partial: Partial<WidgetChatUiState>) => {
    state = Object.freeze({ ...state, ...partial });
    notify();
  };

  const setDraft = (value: string) => {
    const nextValue = typeof value === "string" ? value : "";
    let validationError: string | null = null;
    if (nextValue.length > MAX_WIDGET_UI_MESSAGE_LENGTH) {
      validationError = `Message cannot exceed ${MAX_WIDGET_UI_MESSAGE_LENGTH} characters.`;
    }
    setState({
      draft: nextValue,
      validationError,
    });
  };

  const submitMessage = (explicitText?: string): boolean => {
    if (!bridge.isInitialized()) {
      setState({
        validationError: "Chat window is still connecting. Please wait a moment.",
      });
      return false;
    }

    // Prevent concurrent repeated submissions while a turn is already in flight
    if (state.pendingClientMessageId !== null) {
      return false;
    }

    const rawText = explicitText !== undefined ? explicitText : state.draft;
    const validation = validateWidgetMessage(rawText);
    if (!validation.isValid || !validation.cleanedMessage) {
      setState({
        validationError:
          rawText.trim().length > MAX_WIDGET_UI_MESSAGE_LENGTH
            ? `Message cannot exceed ${MAX_WIDGET_UI_MESSAGE_LENGTH} characters.`
            : null,
      });
      return false;
    }

    const cleanedMessage = validation.cleanedMessage;
    const clientMessageId = generateId();
    const userMessage: ChatUIMessage = {
      id: clientMessageId,
      requestId: clientMessageId,
      role: "user",
      content: cleanedMessage,
      createdAt: nowIso(),
      status: "sending",
      direction: detectTextDirection(cleanedMessage),
    };

    const previousDraft = state.draft;
    setState({
      messages: [...state.messages, userMessage],
      draft: explicitText === undefined ? "" : previousDraft,
      pendingClientMessageId: clientMessageId,
      failedRequest: null,
      activeError: null,
      validationError: null,
    });

    const sent = bridge.sendMessage(clientMessageId, cleanedMessage);
    if (!sent) {
      const dispatchErr: ParentChatErrorPayload = {
        clientMessageId,
        code: "UNAVAILABLE",
        message: "Unable to reach the chat host right now. Please try again.",
        retryable: false,
      };
      setState({
        messages: state.messages.map((m) =>
          m.requestId === clientMessageId && m.role === "user"
            ? { ...m, status: "error" as const, errorMessage: dispatchErr.message }
            : m
        ),
        pendingClientMessageId: null,
        activeError: dispatchErr,
        failedRequest: null,
      });
      return false;
    }

    return true;
  };

  const retryMessage = (targetClientMessageId?: string): boolean => {
    if (!bridge.isInitialized() || state.pendingClientMessageId !== null) {
      return false;
    }

    const candidateId = targetClientMessageId ?? state.failedRequest?.clientMessageId;
    if (!candidateId) {
      return false;
    }

    const failedUserMsg = state.messages.find(
      (m) => m.role === "user" && m.requestId === candidateId && m.status === "error"
    );
    if (!failedUserMsg) {
      return false;
    }

    if (
      state.activeError &&
      state.activeError.clientMessageId === candidateId &&
      state.activeError.retryable === false
    ) {
      return false;
    }

    setState({
      messages: state.messages.map((m) =>
        m.role === "user" && m.requestId === candidateId
          ? { ...m, status: "sending" as const, errorMessage: undefined }
          : m
      ),
      pendingClientMessageId: candidateId,
      failedRequest: null,
      activeError: null,
      validationError: null,
    });

    const sent = bridge.retryRequest(candidateId);
    if (!sent) {
      const retryErr: ParentChatErrorPayload = {
        clientMessageId: candidateId,
        code: "UNAVAILABLE",
        message: "Unable to retry this message right now.",
        retryable: false,
      };
      setState({
        messages: state.messages.map((m) =>
          m.role === "user" && m.requestId === candidateId
            ? { ...m, status: "error" as const, errorMessage: retryErr.message }
            : m
        ),
        pendingClientMessageId: null,
        activeError: retryErr,
        failedRequest: null,
      });
      return false;
    }

    return true;
  };

  const clearConversation = () => {
    if (bridge.isInitialized()) {
      bridge.clearConversation();
    }
    setState({
      messages: [],
      pendingClientMessageId: null,
      failedRequest: null,
      activeError: null,
      validationError: null,
      hasUnreadReply: false,
      announcementText: "Started a new local conversation.",
    });
  };

  const handleBridgeReply = (reply: ParentChatReplyPayload) => {
    // Reject late, unrelated, or non-pending replies
    if (
      state.pendingClientMessageId === null ||
      reply.clientMessageId !== state.pendingClientMessageId
    ) {
      return;
    }

    // Deduplicate if reply ID or clientMessageId assistant bubble already exists
    const alreadyRendered = state.messages.some(
      (m) =>
        m.role === "assistant" &&
        (m.requestId === reply.clientMessageId || m.id === reply.message.id)
    );
    if (alreadyRendered) {
      setState({
        pendingClientMessageId: null,
        failedRequest: null,
        activeError: null,
      });
      return;
    }

    const updatedMessages = state.messages.map((m) =>
      m.role === "user" && m.requestId === reply.clientMessageId
        ? { ...m, status: "sent" as const, errorMessage: undefined }
        : m
    );

    const assistantMessage: ChatUIMessage = {
      id: reply.message.id,
      requestId: reply.clientMessageId,
      role: "assistant",
      content: reply.message.content,
      createdAt: reply.message.createdAt,
      status: "sent",
      direction: detectTextDirection(reply.message.content),
    };

    setState({
      messages: [...updatedMessages, assistantMessage],
      pendingClientMessageId: null,
      failedRequest: null,
      activeError: null,
      hasUnreadReply: !bridge.isOpen(),
      announcementText: `Assistant replied: ${reply.message.content}`,
    });
  };

  const handleBridgeError = (error: ParentChatErrorPayload) => {
    if (error.clientMessageId !== null) {
      // Ignore stale/unrelated errors when a different request is pending or none is pending
      if (state.pendingClientMessageId !== error.clientMessageId) {
        return;
      }
    } else if (state.pendingClientMessageId === null) {
      // General bridge error without an active pending request
      setState({
        activeError: error,
        announcementText: error.message,
      });
      return;
    }

    const targetId = error.clientMessageId ?? state.pendingClientMessageId;
    const failedUserMsg = targetId
      ? state.messages.find((m) => m.role === "user" && m.requestId === targetId)
      : undefined;

    const updatedMessages = targetId
      ? state.messages.map((m) =>
          m.role === "user" && m.requestId === targetId
            ? { ...m, status: "error" as const, errorMessage: error.message }
            : m
        )
      : state.messages;

    setState({
      messages: updatedMessages,
      pendingClientMessageId: null,
      activeError: error,
      failedRequest:
        error.retryable && failedUserMsg && targetId
          ? { clientMessageId: targetId, message: failedUserMsg.content }
          : null,
      announcementText: error.message,
    });
  };

  const syncBridgeState = (params: { isInitialized: boolean; isOpen: boolean }) => {
    if (params.isOpen && state.hasUnreadReply) {
      setState({ hasUnreadReply: false });
    }
    if (!params.isInitialized && state.pendingClientMessageId !== null) {
      const pendingId = state.pendingClientMessageId;
      const disconnectedErr: ParentChatErrorPayload = {
        clientMessageId: pendingId,
        code: "UNAVAILABLE",
        message: "Connection to the host window was interrupted. Please retry once connected.",
        retryable: true,
      };
      const pendingUserMsg = state.messages.find(
        (m) => m.role === "user" && m.requestId === pendingId
      );
      setState({
        messages: state.messages.map((m) =>
          m.role === "user" && m.requestId === pendingId
            ? { ...m, status: "error" as const, errorMessage: disconnectedErr.message }
            : m
        ),
        pendingClientMessageId: null,
        activeError: disconnectedErr,
        failedRequest: pendingUserMsg
          ? { clientMessageId: pendingId, message: pendingUserMsg.content }
          : null,
      });
    }
  };

  return {
    getSnapshot: () => state,
    getServerSnapshot: () => INITIAL_UI_STATE,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setBridgeAdapter: (nextAdapter: WidgetChatBridgeAdapter) => {
      bridge = nextAdapter;
    },
    setDraft,
    submitMessage,
    retryMessage,
    clearConversation,
    handleBridgeReply,
    handleBridgeError,
    syncBridgeState,
  };
}

const DISCONNECTED_BRIDGE_ADAPTER: WidgetChatBridgeAdapter = {
  isInitialized: () => false,
  isOpen: () => false,
  sendMessage: () => false,
  retryRequest: () => false,
  clearConversation: () => false,
};

export interface UseWidgetChatOptions {
  widgetId: string | null;
  verifiedParentOrigin: string | null;
  chatEnabled: boolean;
}

export interface UseWidgetChatReturn extends WidgetChatUiState {
  bridge: UseWidgetBridgeReturn;
  isSending: boolean;
  canRetry: boolean;
  setDraft: (value: string) => void;
  submitMessage: (explicitText?: string) => boolean;
  retryMessage: (clientMessageId?: string) => boolean;
  clearConversation: () => void;
  requestClose: () => boolean;
}

/**
 * React hook orchestrating iframe chat UI state strictly over `useWidgetBridge()`.
 */
export function useWidgetChat(options: UseWidgetChatOptions): UseWidgetChatReturn {
  const { widgetId, verifiedParentOrigin, chatEnabled } = options;

  const store = useMemo(
    () =>
      createWidgetChatStore({
        bridge: DISCONNECTED_BRIDGE_ADAPTER,
      }),
    []
  );

  const bridge = useWidgetBridge({
    widgetId,
    verifiedParentOrigin,
    chatEnabled,
    onChatReply: store.handleBridgeReply,
    onChatError: store.handleBridgeError,
  });

  useEffect(() => {
    store.setBridgeAdapter({
      isInitialized: () => bridge.isInitialized,
      isOpen: () => bridge.isOpen,
      sendMessage: bridge.sendMessage,
      retryRequest: bridge.retryRequest,
      clearConversation: bridge.clearConversation,
    });
    store.syncBridgeState({
      isInitialized: bridge.isInitialized,
      isOpen: bridge.isOpen,
    });
  }, [
    store,
    bridge.isInitialized,
    bridge.isOpen,
    bridge.sendMessage,
    bridge.retryRequest,
    bridge.clearConversation,
  ]);

  const snapshot = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getServerSnapshot
  );

  return {
    ...snapshot,
    bridge,
    isSending: snapshot.pendingClientMessageId !== null,
    canRetry:
      snapshot.pendingClientMessageId === null &&
      snapshot.failedRequest !== null &&
      snapshot.activeError?.retryable === true,
    setDraft: store.setDraft,
    submitMessage: store.submitMessage,
    retryMessage: store.retryMessage,
    clearConversation: store.clearConversation,
    requestClose: bridge.requestClose,
  };
}
