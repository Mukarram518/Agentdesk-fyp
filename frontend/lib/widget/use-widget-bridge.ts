"use client";

import { useEffect, useMemo, useSyncExternalStore } from "react";
import { isValidWidgetUuid, normalizeWidgetOrigin } from "@/lib/widget/csp";
import {
  type ParentChatErrorPayload,
  type ParentChatReplyPayload,
  createBridgeEnvelope,
  parseParentToIframeMessage,
} from "@/lib/widget/bridge-protocol";

export type WidgetBridgeStatus =
  | "disabled"
  | "awaiting_challenge"
  | "awaiting_init"
  | "initialized";

export interface WidgetBridgeState {
  bridgeStatus: WidgetBridgeStatus;
  instanceId: string | null;
  isInitialized: boolean;
  isOpen: boolean;
  lastReply: ParentChatReplyPayload | null;
  lastError: ParentChatErrorPayload | null;
}

export interface BridgeWindowAdapter {
  parent?: {
    postMessage: (message: unknown, targetOrigin: string) => void;
  } | null;
  addEventListener: (
    type: string,
    listener: (event: MessageEvent) => void
  ) => void;
  removeEventListener: (
    type: string,
    listener: (event: MessageEvent) => void
  ) => void;
}

export interface IframeBridgeControllerOptions {
  widgetId?: string | null;
  verifiedParentOrigin?: string | null;
  businessName?: string | null;
  greeting?: string | null;
  languagePriority?: string[];
  chatEnabled?: boolean;
  windowTarget?: BridgeWindowAdapter | null;
  onChatReply?: (reply: ParentChatReplyPayload) => void;
  onChatError?: (error: ParentChatErrorPayload) => void;
}

export interface IframeBridgeController {
  mount: () => () => void;
  setCallbacks: (callbacks: {
    onChatReply?: (reply: ParentChatReplyPayload) => void;
    onChatError?: (error: ParentChatErrorPayload) => void;
  }) => void;
  getSnapshot: () => WidgetBridgeState;
  getServerSnapshot: () => WidgetBridgeState;
  subscribe: (listener: () => void) => () => void;
  sendMessage: (clientMessageId: string, message: string) => boolean;
  retryRequest: (clientMessageId: string) => boolean;
  clearConversation: () => boolean;
  requestClose: () => boolean;
}

function buildInitialState(enabled: boolean): WidgetBridgeState {
  return Object.freeze({
    bridgeStatus: enabled ? "awaiting_challenge" : "disabled",
    instanceId: null,
    isInitialized: false,
    isOpen: false,
    lastReply: null,
    lastError: null,
  });
}

/**
 * Pure iframe-side postMessage runtime controller.
 *
 * Security invariants:
 * - Never falls back to raw URL query parameters for parent origin.
 * - Remains disabled (zero listeners, zero outgoing messages) unless both
 *   `widgetId` and server-verified `verifiedParentOrigin` are valid and `chatEnabled` is true.
 * - Requires exact `event.origin === verifiedParentOrigin` and `event.source === window.parent`.
 * - Enforces single-use challenge consumption on initialization and rejects pre-INIT commands.
 * - Always delivers outbound postMessage frames with explicit `verifiedParentOrigin` targetOrigin.
 */
export function createIframeBridgeController(
  options: IframeBridgeControllerOptions
): IframeBridgeController {
  const normalizedWidgetId = isValidWidgetUuid(options.widgetId)
    ? options.widgetId.trim().toLowerCase()
    : null;
  const normalizedParentOrigin = normalizeWidgetOrigin(options.verifiedParentOrigin);
  const isBridgeEnabled =
    Boolean(normalizedWidgetId) &&
    Boolean(normalizedParentOrigin) &&
    options.chatEnabled !== false;

  const serverSnapshot = buildInitialState(isBridgeEnabled);
  let state: WidgetBridgeState = serverSnapshot;
  let onChatReplyCb = options.onChatReply;
  let onChatErrorCb = options.onChatError;
  const listeners = new Set<() => void>();

  let isMounted = false;
  let pendingHandshake: { instanceId: string; challenge: string } | null = null;
  const consumedChallenges = new Set<string>();
  let messageListener: ((event: MessageEvent) => void) | null = null;

  const notify = () => {
    for (const listener of listeners) {
      listener();
    }
  };

  const setState = (partial: Partial<WidgetBridgeState>) => {
    state = Object.freeze({ ...state, ...partial });
    notify();
  };

  const getTargetWindow = (): BridgeWindowAdapter | null => {
    if (options.windowTarget !== undefined) {
      return options.windowTarget;
    }
    return typeof window !== "undefined" ? (window as unknown as BridgeWindowAdapter) : null;
  };

  const postToParent = (envelope: unknown): boolean => {
    if (!isBridgeEnabled || !normalizedParentOrigin) {
      return false;
    }
    const win = getTargetWindow();
    const parentWin = win?.parent ?? null;
    if (!win || !parentWin || parentWin === (win as unknown) || typeof parentWin.postMessage !== "function") {
      return false;
    }
    parentWin.postMessage(envelope, normalizedParentOrigin);
    return true;
  };

  const handleMessage = (event: MessageEvent) => {
    if (!isBridgeEnabled || !normalizedWidgetId || !normalizedParentOrigin) {
      return;
    }

    const win = getTargetWindow();
    const parentWin = win?.parent ?? null;
    if (
      !event ||
      event.origin !== normalizedParentOrigin ||
      !parentWin ||
      parentWin === (win as unknown) ||
      event.source !== parentWin
    ) {
      return;
    }

    const parsed = parseParentToIframeMessage(event.data);
    if (!parsed.ok) {
      return;
    }

    const msg = parsed.value;

    if (msg.type === "AGENTDESK_CHALLENGE") {
      if (msg.payload.widgetId !== normalizedWidgetId) {
        return;
      }
      // Reject replays once initialized or if challenge was already consumed
      if (state.isInitialized || consumedChallenges.has(msg.payload.challenge)) {
        return;
      }

      pendingHandshake = {
        instanceId: msg.payload.instanceId,
        challenge: msg.payload.challenge,
      };
      setState({
        bridgeStatus: "awaiting_init",
        instanceId: msg.payload.instanceId,
      });

      const readyEnvelope = createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: normalizedWidgetId,
        instanceId: msg.payload.instanceId,
        challenge: msg.payload.challenge,
      });
      postToParent(readyEnvelope);
      return;
    }

    if (msg.type === "AGENTDESK_INIT") {
      if (
        msg.payload.widgetId !== normalizedWidgetId ||
        !pendingHandshake ||
        msg.payload.instanceId !== pendingHandshake.instanceId ||
        state.isInitialized
      ) {
        return;
      }

      consumedChallenges.add(pendingHandshake.challenge);
      pendingHandshake = null;

      setState({
        bridgeStatus: "initialized",
        instanceId: msg.payload.instanceId,
        isInitialized: true,
        isOpen: msg.payload.isOpen,
      });
      return;
    }

    // Reject all normal events prior to completed challenge -> READY -> INIT handshake
    if (!state.isInitialized) {
      return;
    }

    switch (msg.type) {
      case "AGENTDESK_OPEN":
        setState({ isOpen: true });
        return;
      case "AGENTDESK_CLOSE":
        setState({ isOpen: false });
        return;
      case "AGENTDESK_CHAT_REPLY":
        setState({ lastReply: msg.payload, lastError: null });
        onChatReplyCb?.(msg.payload);
        return;
      case "AGENTDESK_CHAT_ERROR":
        setState({ lastError: msg.payload });
        onChatErrorCb?.(msg.payload);
        return;
    }
  };

  const unmount = () => {
    if (!isMounted) {
      return;
    }
    const win = getTargetWindow();
    if (win && messageListener && typeof win.removeEventListener === "function") {
      win.removeEventListener("message", messageListener);
    }
    messageListener = null;
    isMounted = false;
  };

  const mount = (): (() => void) => {
    if (!isBridgeEnabled) {
      return () => {};
    }
    if (isMounted) {
      return unmount;
    }
    const win = getTargetWindow();
    if (!win || typeof win.addEventListener !== "function") {
      return () => {};
    }
    messageListener = handleMessage;
    win.addEventListener("message", messageListener);
    isMounted = true;
    return unmount;
  };

  const sendMessage = (clientMessageId: string, message: string): boolean => {
    if (!state.isInitialized) {
      return false;
    }
    try {
      const envelope = createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId,
        message,
      });
      return postToParent(envelope);
    } catch {
      return false;
    }
  };

  const retryRequest = (clientMessageId: string): boolean => {
    if (!state.isInitialized) {
      return false;
    }
    try {
      const envelope = createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", {
        clientMessageId,
      });
      return postToParent(envelope);
    } catch {
      return false;
    }
  };

  const clearConversation = (): boolean => {
    if (!state.isInitialized) {
      return false;
    }
    const envelope = createBridgeEnvelope("AGENTDESK_CLEAR_CONVERSATION", {});
    return postToParent(envelope);
  };

  const requestClose = (): boolean => {
    if (!state.isInitialized) {
      return false;
    }
    const envelope = createBridgeEnvelope("AGENTDESK_CLOSE_REQUEST", {});
    return postToParent(envelope);
  };

  return {
    mount,
    setCallbacks: (callbacks: {
      onChatReply?: (payload: ParentChatReplyPayload) => void;
      onChatError?: (payload: ParentChatErrorPayload) => void;
    }) => {
      onChatReplyCb = callbacks.onChatReply;
      onChatErrorCb = callbacks.onChatError;
    },
    getSnapshot: () => state,
    getServerSnapshot: () => serverSnapshot,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    sendMessage,
    retryRequest,
    clearConversation,
    requestClose,
  };
}

export interface UseWidgetBridgeReturn extends WidgetBridgeState {
  sendMessage: (clientMessageId: string, message: string) => boolean;
  retryRequest: (clientMessageId: string) => boolean;
  clearConversation: () => boolean;
  requestClose: () => boolean;
}

/**
 * Isolated React hook binding the hosted iframe UI to its parent loader
 * exclusively via server-verified `verifiedParentOrigin` and protocol validation.
 */
export function useWidgetBridge(
  options: IframeBridgeControllerOptions
): UseWidgetBridgeReturn {
  const controller = useMemo(() => {
    return createIframeBridgeController({
      widgetId: options.widgetId,
      verifiedParentOrigin: options.verifiedParentOrigin,
      chatEnabled: options.chatEnabled,
      windowTarget: options.windowTarget,
    });
  }, [
    options.widgetId,
    options.verifiedParentOrigin,
    options.chatEnabled,
    options.windowTarget,
  ]);

  useEffect(() => {
    controller.setCallbacks({
      onChatReply: options.onChatReply,
      onChatError: options.onChatError,
    });
  }, [controller, options.onChatReply, options.onChatError]);

  useEffect(() => {
    return controller.mount();
  }, [controller]);

  const snapshot = useSyncExternalStore(
    controller.subscribe,
    controller.getSnapshot,
    controller.getServerSnapshot
  );

  return {
    ...snapshot,
    sendMessage: controller.sendMessage,
    retryRequest: controller.retryRequest,
    clearConversation: controller.clearConversation,
    requestClose: controller.requestClose,
  };
}
