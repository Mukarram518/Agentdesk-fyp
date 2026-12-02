import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { PublicWidgetEmbedShell } from "../components/widget/PublicWidgetEmbedShell";
import { ChatMessageItem } from "../components/chat/ChatMessageItem";
import { createBridgeEnvelope } from "../lib/widget/bridge-protocol";
import {
  type BridgeWindowAdapter,
  createIframeBridgeController,
} from "../lib/widget/use-widget-bridge";
import {
  createWidgetChatStore,
  resolveWidgetLanguagePresentation,
} from "../lib/widget/widget-chat-store";
import type { ChatUIMessage } from "../types/chat";

const FRONTEND_ROOT = path.resolve(process.cwd());
const WIDGET_ID = "550e8400-e29b-41d4-a716-446655440000";
const PARENT_ORIGIN = "https://merchant.example.com";
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

function createIntegratedIframeStoreHarness() {
  const postedToParent: Array<{ data: unknown; targetOrigin: string }> = [];
  const listeners = new Map<string, Array<(ev: MessageEvent) => void>>();
  const fakeParent = {
    postMessage: (data: unknown, targetOrigin: string) => {
      postedToParent.push({ data, targetOrigin });
    },
  };
  const win: BridgeWindowAdapter = {
    parent: fakeParent,
    addEventListener: (type, fn) => {
      const list = listeners.get(type) ?? [];
      list.push(fn);
      listeners.set(type, list);
    },
    removeEventListener: (type, fn) => {
      listeners.set(
        type,
        (listeners.get(type) ?? []).filter((entry) => entry !== fn)
      );
    },
  };

  const store = createWidgetChatStore({
    bridge: {
      isInitialized: () => false,
      isOpen: () => false,
      sendMessage: () => false,
      retryRequest: () => false,
      clearConversation: () => false,
    },
  });

  const bridge = createIframeBridgeController({
    widgetId: WIDGET_ID,
    verifiedParentOrigin: PARENT_ORIGIN,
    chatEnabled: true,
    windowTarget: win,
    onChatReply: store.handleBridgeReply,
    onChatError: store.handleBridgeError,
  });

  store.setBridgeAdapter({
    isInitialized: () => bridge.getSnapshot().isInitialized,
    isOpen: () => bridge.getSnapshot().isOpen,
    sendMessage: bridge.sendMessage,
    retryRequest: bridge.retryRequest,
    clearConversation: bridge.clearConversation,
  });

  const unsubBridge = bridge.subscribe(() => {
    const snap = bridge.getSnapshot();
    store.syncBridgeState({
      isInitialized: snap.isInitialized,
      isOpen: snap.isOpen,
    });
  });

  const unmount = bridge.mount();

  const dispatchFromParent = (envelope: unknown, origin = PARENT_ORIGIN) => {
    for (const fn of [...(listeners.get("message") ?? [])]) {
      fn({ origin, source: fakeParent, data: envelope } as unknown as MessageEvent);
    }
  };

  const completeHandshake = (initialOpen = true) => {
    const instanceId = "111e8400-e29b-41d4-a716-446655440000";
    const challenge = "AbCdEfGhIjKlMnOpQrStUvWxYz123456";
    dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHALLENGE", {
        widgetId: WIDGET_ID,
        instanceId,
        challenge,
      })
    );
    dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_INIT", {
        widgetId: WIDGET_ID,
        instanceId,
        isOpen: initialOpen,
      })
    );
  };

  return {
    postedToParent,
    bridge,
    store,
    dispatchFromParent,
    completeHandshake,
    dispose: () => {
      unsubBridge();
      unmount();
    },
  };
}

describe("Phase 7B.4: Hosted Iframe Customer Chat UI", () => {
  test("1, 2, 13, 14: renders verified business identity, greeting, Urdu/English direction, mobile safety, and accessibility controls", () => {
    const htmlEn = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: WIDGET_ID,
        verifiedParentOrigin: PARENT_ORIGIN,
        businessName: "Crescent Dental Care <Main>",
        greeting: "Welcome! How can our dental team help you today?",
        languagePriority: ["en", "ur"],
        chatEnabled: true,
      })
    );

    // 1 & 2. Verified business identity + XSS-safe greeting (never hardcoded)
    assert.ok(htmlEn.includes('data-testid="widget-embed-shell"'));
    assert.ok(htmlEn.includes('data-verified-origin="true"'));
    assert.ok(htmlEn.includes("Crescent Dental Care &lt;Main&gt;"));
    assert.ok(!htmlEn.includes("<Main>"));
    assert.ok(htmlEn.includes("Welcome! How can our dental team help you today?"));
    assert.ok(!htmlEn.includes("Preview AI Assistant"));

    // 14. Accessible controls, semantic label/log/live region, mobile safe layout, reduced-motion
    assert.ok(htmlEn.includes('data-testid="widget-chat-header"'));
    assert.ok(htmlEn.includes('data-testid="widget-clear-button"'));
    assert.ok(htmlEn.includes('data-testid="widget-close-button"'));
    assert.ok(htmlEn.includes('data-testid="widget-message-list"'));
    assert.ok(htmlEn.includes('role="log"'));
    assert.ok(htmlEn.includes('aria-live="polite"'));
    assert.ok(htmlEn.includes('data-testid="widget-live-region"'));
    assert.ok(htmlEn.includes('<label for="widget-chat-input"'));
    assert.ok(htmlEn.includes('data-testid="widget-chat-input"'));
    assert.ok(htmlEn.includes('data-testid="widget-send-button"'));
    assert.ok(htmlEn.includes("overflow-x-hidden"));
    assert.ok(htmlEn.includes("h-dvh"));
    assert.ok(htmlEn.includes("motion-reduce:"));
    assert.ok(!htmlEn.includes("bg-warm-ivory"));

    // 13. Urdu-first configuration + RTL greeting & bubbles
    const htmlUr = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: WIDGET_ID,
        verifiedParentOrigin: PARENT_ORIGIN,
        businessName: "لاہور کلینک",
        greeting: "خوش آمدید! ہم آپ کی کیا مدد کر سکتے ہیں؟",
        languagePriority: ["ur", "en"],
        chatEnabled: true,
      })
    );
    assert.ok(htmlUr.includes('data-language-priority="ur,en"'));
    assert.ok(htmlUr.includes('dir="rtl"'));
    assert.ok(htmlUr.includes("شروع کرنے کے لیے سوال منتخب کریں:"));

    // Mixed Urdu-English & English message bubble directions
    const urduMsg: ChatUIMessage = {
      id: "m1",
      role: "user",
      content: "AgentDesk کے بارے میں معلومات دیں",
      createdAt: "2026-12-01T12:00:00Z",
      status: "sent",
      direction: "rtl",
    };
    const engMsg: ChatUIMessage = {
      id: "m2",
      role: "assistant",
      content: "Sure! We offer 24/7 booking.",
      createdAt: "2026-12-01T12:00:02Z",
      status: "sent",
      direction: "ltr",
    };
    assert.ok(renderToStaticMarkup(React.createElement(ChatMessageItem, { message: urduMsg })).includes('dir="rtl"'));
    assert.ok(renderToStaticMarkup(React.createElement(ChatMessageItem, { message: engMsg })).includes('dir="ltr"'));

    const langUr = resolveWidgetLanguagePresentation(["ur", "en"]);
    assert.strictEqual(langUr.primaryLanguage, "ur");
    assert.strictEqual(langUr.isUrduPrimary, true);
    assert.strictEqual(langUr.starterPrompts[0].direction, "rtl");
  });

  test("3. Renders fail-closed unavailable and customer-friendly disabled-chat states without interactive controls", () => {
    const unverifiedHtml = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: WIDGET_ID,
        verifiedParentOrigin: null,
        businessName: "Hidden Origin Corp",
        chatEnabled: true,
      })
    );
    assert.ok(unverifiedHtml.includes('data-testid="widget-embed-unavailable"'));
    assert.ok(unverifiedHtml.includes('data-verified-origin="false"'));
    assert.ok(!unverifiedHtml.includes('data-testid="widget-chat-input"'));

    const disabledHtml = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: WIDGET_ID,
        verifiedParentOrigin: PARENT_ORIGIN,
        businessName: "Clinic Closed",
        chatEnabled: false,
      })
    );
    assert.ok(disabledHtml.includes('data-testid="widget-embed-disabled"'));
    assert.ok(disabledHtml.includes('data-chat-enabled="false"'));
    assert.ok(disabledHtml.includes("Clinic Closed"));
    assert.ok(disabledHtml.includes("Web chat is currently disabled"));
    assert.ok(!disabledHtml.includes('data-testid="widget-chat-input"'));
    assert.ok(!disabledHtml.includes('data-testid="widget-send-button"'));
  });

  test("4, 5, 6: validates empty/whitespace/oversized inputs, generates CSPRNG UUIDs, shows loading state, and blocks concurrent submits", () => {
    const harness = createIntegratedIframeStoreHarness();
    harness.completeHandshake(true);

    const postedBefore = harness.postedToParent.length;

    // 5a. Empty and whitespace-only drafts do not send anything
    harness.store.setDraft("");
    assert.strictEqual(harness.store.submitMessage(), false);
    harness.store.setDraft("   \n\t   ");
    assert.strictEqual(harness.store.submitMessage(), false);
    assert.strictEqual(harness.postedToParent.length, postedBefore);
    assert.strictEqual(harness.store.getSnapshot().messages.length, 0);

    // 5b. Over-limit message fails validation cleanly
    harness.store.setDraft("a".repeat(2005));
    assert.ok(harness.store.getSnapshot().validationError?.includes("2000"));
    assert.strictEqual(harness.store.submitMessage(), false);
    assert.strictEqual(harness.postedToParent.length, postedBefore);

    // 4. Valid customer message sends AGENTDESK_SEND_MESSAGE with UUIDv4 clientMessageId
    harness.store.setDraft("  Hello, what are your consultation fees?  ");
    assert.strictEqual(harness.store.submitMessage(), true);

    const snapSending = harness.store.getSnapshot();
    assert.strictEqual(snapSending.draft, "");
    assert.strictEqual(snapSending.messages.length, 1);
    assert.strictEqual(snapSending.messages[0].status, "sending");
    assert.strictEqual(snapSending.messages[0].content, "Hello, what are your consultation fees?");
    assert.ok(UUID_RE.test(snapSending.pendingClientMessageId!));

    assert.strictEqual(harness.postedToParent.length, postedBefore + 1);
    const sentFrame = harness.postedToParent[harness.postedToParent.length - 1];
    assert.strictEqual(sentFrame.targetOrigin, PARENT_ORIGIN);
    assert.deepStrictEqual(sentFrame.data, {
      source: "agentdesk-widget",
      version: 1,
      type: "AGENTDESK_SEND_MESSAGE",
      payload: {
        clientMessageId: snapSending.pendingClientMessageId,
        message: "Hello, what are your consultation fees?",
      },
    });

    // 6. Second submit while still sending is prevented cleanly
    assert.strictEqual(harness.store.submitMessage("Another quick click"), false);
    assert.strictEqual(harness.postedToParent.length, postedBefore + 1);
    assert.strictEqual(harness.store.getSnapshot().messages.length, 1);

    harness.dispose();
  });

  test("7, 8, 9, 10: correlates replies by clientMessageId, ignores late/duplicate/unrelated replies, and retries with EXACT original clientMessageId", () => {
    const harness = createIntegratedIframeStoreHarness();
    harness.completeHandshake(true);

    harness.store.setDraft("Need doctor availability");
    assert.strictEqual(harness.store.submitMessage(), true);
    const originalId = harness.store.getSnapshot().pendingClientMessageId!;

    // 8. Unrelated clientMessageId reply must be ignored while original remains pending
    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: "999e8400-e29b-41d4-a716-446655440999",
        conversationId: "888e8400-e29b-41d4-a716-446655440888",
        message: {
          id: "777e8400-e29b-41d4-a716-446655440777",
          role: "assistant",
          content: "Wrong correlation",
          createdAt: "2026-12-01T12:00:00Z",
        },
      })
    );
    assert.strictEqual(harness.store.getSnapshot().messages.length, 1);
    assert.strictEqual(harness.store.getSnapshot().pendingClientMessageId, originalId);

    // 9a. Retryable error preserves failed user bubble and exposes retry banner without duplicating user bubble
    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_ERROR", {
        clientMessageId: originalId,
        code: "NETWORK_ERROR",
        message: "Unable to reach the chat service. Check your connection and try again.",
        retryable: true,
      })
    );
    const errSnap = harness.store.getSnapshot();
    assert.strictEqual(errSnap.pendingClientMessageId, null);
    assert.strictEqual(errSnap.messages[0].status, "error");
    assert.strictEqual(errSnap.failedRequest?.clientMessageId, originalId);
    assert.strictEqual(errSnap.activeError?.retryable, true);

    // 10a. Late reply for failed message while no longer pending must be ignored until retry
    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: originalId,
        conversationId: "888e8400-e29b-41d4-a716-446655440111",
        message: {
          id: "777e8400-e29b-41d4-a716-446655440111",
          role: "assistant",
          content: "Stale late reply",
          createdAt: "2026-12-01T12:00:01Z",
        },
      })
    );
    assert.strictEqual(harness.store.getSnapshot().messages.length, 1);

    // 9b. Retrying uses EXACT SAME original clientMessageId and sends AGENTDESK_RETRY_REQUEST
    const postedBeforeRetry = harness.postedToParent.length;
    assert.strictEqual(harness.store.retryMessage(), true);
    assert.strictEqual(harness.postedToParent.length, postedBeforeRetry + 1);
    assert.deepStrictEqual(harness.postedToParent[harness.postedToParent.length - 1].data, {
      source: "agentdesk-widget",
      version: 1,
      type: "AGENTDESK_RETRY_REQUEST",
      payload: {
        clientMessageId: originalId,
      },
    });
    const retrySnap = harness.store.getSnapshot();
    assert.strictEqual(retrySnap.messages.length, 1, "Retry must not create duplicate user message bubble");
    assert.strictEqual(retrySnap.messages[0].status, "sending");
    assert.strictEqual(retrySnap.pendingClientMessageId, originalId);

    // 7. Valid correlated reply updates user bubble -> sent, adds Urdu/English assistant bubble once
    const validReplyEnvelope = createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
      clientMessageId: originalId,
      conversationId: "888e8400-e29b-41d4-a716-446655440222",
      message: {
        id: "777e8400-e29b-41d4-a716-446655440222",
        role: "assistant",
        content: "ڈاکٹر صاحب صبح 10 بجے سے دستیاب ہیں۔",
        createdAt: "2026-12-01T12:00:05Z",
      },
    });
    harness.dispatchFromParent(validReplyEnvelope);

    const okSnap = harness.store.getSnapshot();
    assert.strictEqual(okSnap.pendingClientMessageId, null);
    assert.strictEqual(okSnap.messages.length, 2);
    assert.strictEqual(okSnap.messages[0].status, "sent");
    assert.strictEqual(okSnap.messages[1].role, "assistant");
    assert.strictEqual(okSnap.messages[1].direction, "rtl");
    assert.ok(okSnap.announcementText.includes("ڈاکٹر صاحب"));
    // Conversation ID & JWT never stored in UI state
    assert.strictEqual("conversationId" in okSnap, false);
    assert.strictEqual("token" in okSnap, false);

    // 10b. Duplicate replay of exact same reply must produce zero extra bubbles
    harness.dispatchFromParent(validReplyEnvelope);
    assert.strictEqual(harness.store.getSnapshot().messages.length, 2);

    harness.dispose();
  });

  test("11 & 12: handles clear-conversation cleanly, synchronizes open/close state, and tracks unread replies while closed", () => {
    const harness = createIntegratedIframeStoreHarness();
    harness.completeHandshake(false);

    assert.strictEqual(harness.bridge.getSnapshot().isOpen, false);
    harness.dispatchFromParent(createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true }));
    assert.strictEqual(harness.bridge.getSnapshot().isOpen, true);

    // Send & receive reply while open -> no unread indicator; close -> reply arrives while closed -> unread true -> open -> unread false
    harness.store.submitMessage("Hi");
    const m1 = harness.store.getSnapshot().pendingClientMessageId!;
    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: m1,
        conversationId: "111e8400-e29b-41d4-a716-446655440001",
        message: {
          id: "222e8400-e29b-41d4-a716-446655440001",
          role: "assistant",
          content: "Hello!",
          createdAt: "2026-12-01T12:00:00Z",
        },
      })
    );
    assert.strictEqual(harness.store.getSnapshot().hasUnreadReply, false);

    harness.store.submitMessage("Follow up");
    const m2 = harness.store.getSnapshot().pendingClientMessageId!;
    harness.dispatchFromParent(createBridgeEnvelope("AGENTDESK_CLOSE", { isOpen: false }));
    assert.strictEqual(harness.bridge.getSnapshot().isOpen, false);

    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: m2,
        conversationId: "111e8400-e29b-41d4-a716-446655440001",
        message: {
          id: "222e8400-e29b-41d4-a716-446655440002",
          role: "assistant",
          content: "Reply while closed.",
          createdAt: "2026-12-01T12:00:05Z",
        },
      })
    );
    assert.strictEqual(harness.store.getSnapshot().hasUnreadReply, true);

    harness.dispatchFromParent(createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true }));
    assert.strictEqual(harness.store.getSnapshot().hasUnreadReply, false);

    // Close button delegates requestClose -> AGENTDESK_CLOSE_REQUEST
    harness.bridge.requestClose();
    assert.deepStrictEqual(harness.postedToParent[harness.postedToParent.length - 1].data, {
      source: "agentdesk-widget",
      version: 1,
      type: "AGENTDESK_CLOSE_REQUEST",
      payload: {},
    });

    // 11. Clear conversation emits AGENTDESK_CLEAR_CONVERSATION and resets local UI cleanly
    harness.store.clearConversation();
    assert.deepStrictEqual(harness.postedToParent[harness.postedToParent.length - 1].data, {
      source: "agentdesk-widget",
      version: 1,
      type: "AGENTDESK_CLEAR_CONVERSATION",
      payload: {},
    });
    assert.strictEqual(harness.store.getSnapshot().messages.length, 0);
    assert.strictEqual(harness.store.getSnapshot().pendingClientMessageId, null);
    assert.ok(!harness.store.getSnapshot().announcementText.toLowerCase().includes("deleted"));

    // Late reply for m1 after clear must be ignored
    harness.dispatchFromParent(
      createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
        clientMessageId: m1,
        conversationId: "111e8400-e29b-41d4-a716-446655440001",
        message: {
          id: "222e8400-e29b-41d4-a716-446655440099",
          role: "assistant",
          content: "After clear should not show",
          createdAt: "2026-12-01T12:00:10Z",
        },
      })
    );
    assert.strictEqual(harness.store.getSnapshot().messages.length, 0);

    harness.dispose();
  });

  test("15. Confirms iframe UI executes zero direct fetch requests, zero direct postMessage calls in UI files, and holds zero JWTs", () => {
    const shellSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components/widget/PublicWidgetEmbedShell.tsx"),
      "utf8"
    );
    const storeSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "lib/widget/widget-chat-store.ts"),
      "utf8"
    );

    for (const forbidden of [
      "window.postMessage",
      "parent.postMessage",
      "dangerouslySetInnerHTML",
      "innerHTML",
      "localStorage",
      "sessionStorage",
      "document.cookie",
      "/api/v1/chat/",
      "X-Widget-Token",
      "fetch(",
    ]) {
      assert.ok(!shellSource.includes(forbidden), `Shell referenced forbidden '${forbidden}'`);
      assert.ok(!storeSource.includes(forbidden), `Store referenced forbidden '${forbidden}'`);
    }

    const originalFetch = globalThis.fetch;
    let directFetchCalls = 0;
    globalThis.fetch = (() => {
      directFetchCalls++;
      throw new Error("Iframe chat UI must never call fetch");
    }) as typeof fetch;

    try {
      const harness = createIntegratedIframeStoreHarness();
      harness.completeHandshake(true);
      harness.store.submitMessage("Check network isolation");
      const cid = harness.store.getSnapshot().pendingClientMessageId!;
      harness.dispatchFromParent(
        createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
          clientMessageId: cid,
          conversationId: "555e8400-e29b-41d4-a716-446655440000",
          message: {
            id: "666e8400-e29b-41d4-a716-446655440000",
            role: "assistant",
            content: "Confirmed isolated.",
            createdAt: "2026-12-01T12:00:00Z",
          },
        })
      );
      assert.strictEqual(directFetchCalls, 0);
      harness.dispose();
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("16. Composer avoids native HTML form submission so send button works inside sandbox=\"allow-scripts allow-same-origin\"", () => {
    const html = renderToStaticMarkup(
      React.createElement(PublicWidgetEmbedShell, {
        widgetId: WIDGET_ID,
        verifiedParentOrigin: PARENT_ORIGIN,
        businessName: "Sandbox Shop",
        greeting: "Welcome",
        languagePriority: ["en", "ur"],
        chatEnabled: true,
      })
    );

    assert.ok(!/<form\b/i.test(html), "Must not render native <form> without allow-forms sandbox permission");
    assert.ok(!/type="submit"/i.test(html), "Send control must use type=\"button\" inside sandboxed iframe");
    assert.ok(html.includes('data-testid="widget-send-button"'));
    assert.ok(html.includes('type="button"'));
  });
});
