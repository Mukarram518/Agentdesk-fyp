import test, { describe } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { GET as getWidgetLoaderRoute } from "../app/(widget)/widget-loader.js/route";
import {
  WIDGET_BRIDGE_SOURCE,
  WIDGET_BRIDGE_VERSION,
  createBridgeEnvelope,
} from "../lib/widget/bridge-protocol";
import {
  type BridgeWindowAdapter,
  createIframeBridgeController,
} from "../lib/widget/use-widget-bridge";
import { PublicWidgetEmbedShell } from "../components/widget/PublicWidgetEmbedShell";

const WIDGET_ID_A = "550e8400-e29b-41d4-a716-446655440000";
const WIDGET_ID_B = "660e8400-e29b-41d4-a716-446655440111";
const WIDGET_ORIGIN = "https://widget.agentdesk.example";
const PARENT_ORIGIN = "https://merchant.example.com";

function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

interface DispatchedPostMessage {
  data: unknown;
  targetOrigin: string;
}

class RuntimeNode {
  tagName: string;
  namespaceURI: string | null;
  parentNode: RuntimeNode | null = null;
  children: RuntimeNode[] = [];
  attributes = new Map<string, string>();
  listeners = new Map<string, Array<(event: Record<string, unknown>) => void>>();
  shadowRoot: RuntimeNode | null = null;
  contentWindow: {
    postMessage: (data: unknown, targetOrigin: string) => void;
  } | null = null;

  id = "";
  className = "";
  type = "";
  title = "";
  src = "";
  referrerPolicy = "";
  hidden = false;
  textContent = "";

  constructor(tagName: string, namespaceURI: string | null = null) {
    this.tagName = tagName.toLowerCase();
    this.namespaceURI = namespaceURI;
  }

  set innerHTML(_val: string) {
    throw new Error("Unsafe innerHTML used");
  }

  appendChild<T extends RuntimeNode>(child: T): T {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  removeChild<T extends RuntimeNode>(child: T): T {
    this.children = this.children.filter((c) => c !== child);
    child.parentNode = null;
    return child;
  }

  setAttribute(name: string, value: string): void {
    const val = String(value);
    this.attributes.set(name, val);
    if (name === "id") this.id = val;
    if (name === "class") this.className = val;
    if (name === "src") this.src = val;
  }

  getAttribute(name: string): string | null {
    if (name === "id" && this.id) return this.id;
    if (name === "class" && this.className) return this.className;
    if (name === "src" && this.src) return this.src;
    return this.attributes.get(name) ?? null;
  }

  addEventListener(type: string, fn: (event: Record<string, unknown>) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(fn);
    this.listeners.set(type, list);
  }

  dispatchEvent(event: Record<string, unknown>): void {
    const list = this.listeners.get(String(event.type)) ?? [];
    for (const fn of [...list]) {
      fn(event);
    }
  }

  attachShadow(opts: { mode: string }): RuntimeNode {
    void opts;
    const root = new RuntimeNode("#shadow-root");
    this.shadowRoot = root;
    return root;
  }

  focus(): void {
    onFocusCallback(this);
  }

  findAll(predicate: (n: RuntimeNode) => boolean): RuntimeNode[] {
    const out: RuntimeNode[] = [];
    for (const ch of this.children) {
      if (predicate(ch)) out.push(ch);
      out.push(...ch.findAll(predicate));
    }
    return out;
  }

  findByClass(cls: string): RuntimeNode | undefined {
    return this.findAll((n) => n.className.split(/\s+/).includes(cls))[0];
  }

  findByTag(tag: string): RuntimeNode | undefined {
    const lower = tag.toLowerCase();
    return this.findAll((n) => n.tagName === lower)[0];
  }
}

let onFocusCallback: (node: RuntimeNode) => void = () => {};

function createParentRuntimeHarness(pageOrigin: string = PARENT_ORIGIN) {
  let nowMs = 1_700_000_000_000;
  let activeEl: RuntimeNode | null = null;
  onFocusCallback = (node) => {
    activeEl = node;
  };

  const docListeners = new Map<string, Array<(ev: Record<string, unknown>) => void>>();
  const winListeners = new Map<string, Array<(ev: Record<string, unknown>) => void>>();
  const postedToIframe: DispatchedPostMessage[] = [];
  const iframeWindows = new Map<RuntimeNode, { postMessage: (data: unknown, targetOrigin: string) => void }>();

  let nextTimerId = 1;
  const timers = new Map<number, { fireAt: number; fn: () => void }>();

  const html = new RuntimeNode("html");
  const body = new RuntimeNode("body");
  html.appendChild(body);

  const FakeDate = class extends Date {
    static override now(): number {
      return nowMs;
    }
  };

  const documentObj = {
    readyState: "complete",
    body,
    documentElement: html,
    currentScript: null as RuntimeNode | null,
    get activeElement() {
      return activeEl;
    },
    createElement(tag: string): RuntimeNode {
      const node = new RuntimeNode(tag);
      if (tag.toLowerCase() === "iframe") {
        const cw = {
          postMessage(data: unknown, targetOrigin: string) {
            postedToIframe.push({ data, targetOrigin });
          },
        };
        node.contentWindow = cw;
        iframeWindows.set(node, cw);
      }
      return node;
    },
    createElementNS(ns: string, tag: string): RuntimeNode {
      return new RuntimeNode(tag, ns);
    },
    addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      const list = docListeners.get(type) ?? [];
      list.push(fn);
      docListeners.set(type, list);
    },
    removeEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      docListeners.set(
        type,
        (docListeners.get(type) ?? []).filter((f) => f !== fn)
      );
    },
  };

  const windowObj: Record<string, unknown> = {
    location: {
      origin: pageOrigin,
      href: `${pageOrigin}/shop`,
    },
    addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      const list = winListeners.get(type) ?? [];
      list.push(fn);
      winListeners.set(type, list);
    },
    removeEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
      winListeners.set(
        type,
        (winListeners.get(type) ?? []).filter((f) => f !== fn)
      );
    },
    dispatchWindowMessage(event: {
      origin: string;
      source: unknown;
      data: unknown;
    }) {
      for (const fn of [...(winListeners.get("message") ?? [])]) {
        fn(event);
      }
    },
  };

  const ctx = vm.createContext({
    window: windowObj,
    document: documentObj,
    crypto: globalThis.crypto,
    URL,
    Map,
    Set,
    Symbol,
    Object,
    String,
    Boolean,
    Number,
    Array,
    JSON,
    TextEncoder,
    Date: FakeDate,
    Uint8Array,
    isFinite,
    setTimeout: (fn: () => void, ms = 0) => {
      const id = nextTimerId++;
      timers.set(id, { fireAt: nowMs + ms, fn });
      return id;
    },
    clearTimeout: (id: number) => {
      timers.delete(id);
    },
  });

  return {
    windowObj,
    documentObj,
    postedToIframe,
    getActiveElement: () => activeEl,
    getNow: () => nowMs,
    advanceTime(ms: number) {
      nowMs += ms;
      let progressed = true;
      while (progressed) {
        progressed = false;
        for (const [id, t] of [...timers.entries()]) {
          if (t.fireAt <= nowMs) {
            timers.delete(id);
            t.fn();
            progressed = true;
          }
        }
      }
    },
    clearAllTimers() {
      timers.clear();
    },
    getMessageListenerCount(): number {
      return (winListeners.get("message") ?? []).length;
    },
    getRegistryInstance(widgetId: string): Record<string, unknown> | undefined {
      const reg = windowObj[Symbol.for("agentdesk.widget.registry.v1") as unknown as string] as
        | Map<string, Record<string, unknown>>
        | undefined;
      return reg?.get(widgetId.toLowerCase());
    },
    mountLoader(scriptBody: string, widgetId: string, scriptOrigin: string = WIDGET_ORIGIN) {
      const script = new RuntimeNode("script");
      script.setAttribute("src", `${scriptOrigin}/widget-loader.js`);
      script.setAttribute("data-widget-id", widgetId);
      documentObj.currentScript = script;
      try {
        vm.runInContext(scriptBody, ctx);
      } finally {
        documentObj.currentScript = null;
      }
    },
    sendFromIframe(origin: string, source: unknown, data: unknown) {
      (
        windowObj.dispatchWindowMessage as (ev: {
          origin: string;
          source: unknown;
          data: unknown;
        }) => void
      )({ origin, source, data });
    },
  };
}

function createFakeIframeWindow(parentOrigin: string = PARENT_ORIGIN) {
  const listeners = new Map<string, Array<(ev: MessageEvent) => void>>();
  const postedToParent: DispatchedPostMessage[] = [];

  const parentObj = {
    postMessage(data: unknown, targetOrigin: string) {
      postedToParent.push({ data, targetOrigin });
    },
  };

  const win: BridgeWindowAdapter = {
    parent: parentObj,
    addEventListener(type, listener) {
      const list = listeners.get(type) ?? [];
      list.push(listener);
      listeners.set(type, list);
    },
    removeEventListener(type, listener) {
      listeners.set(
        type,
        (listeners.get(type) ?? []).filter((f) => f !== listener)
      );
    },
  };

  return {
    win,
    parentObj,
    postedToParent,
    getListenerCount: () => (listeners.get("message") ?? []).length,
    dispatchParentMessage(origin: string, source: unknown, data: unknown) {
      const list = listeners.get("message") ?? [];
      for (const fn of [...list]) {
        fn({ origin, source, data } as MessageEvent);
      }
    },
    defaultOrigin: parentOrigin,
  };
}

describe("Phase 7B.3.2: Parent / Iframe Secure Runtime Bridge", () => {
  describe("Parent-Side Bridge & One-Time Challenge Handshake", () => {
    test("1-12, 14-15: validates origin/source/envelope/widget/instance/challenge, enforces single-use & expiry, and rejects replays", async () => {
      const scriptBody = await (await getWidgetLoaderRoute()).text();
      const harness = createParentRuntimeHarness();

      harness.mountLoader(scriptBody, WIDGET_ID_A);
      const bodyChildren = harness.documentObj.body.children;
      assert.strictEqual(bodyChildren.length, 1);

      const shadow = bodyChildren[0].shadowRoot!;
      const shell = shadow.findByClass("adw-shell")!;
      const iframe = shadow.findByTag("iframe")!;
      const inst = harness.getRegistryInstance(WIDGET_ID_A)!;

      // Trigger iframe load -> transmits AGENTDESK_CHALLENGE strictly to WIDGET_ORIGIN
      iframe.dispatchEvent({ type: "load" });
      assert.strictEqual(harness.postedToIframe.length, 1);
      const challengeFrame = harness.postedToIframe[0];
      assert.strictEqual(challengeFrame.targetOrigin, WIDGET_ORIGIN);
      assert.notStrictEqual(challengeFrame.targetOrigin, "*");

      const sentChallenge = challengeFrame.data as {
        type: string;
        payload: { widgetId: string; instanceId: string; challenge: string };
      };
      assert.strictEqual(sentChallenge.type, "AGENTDESK_CHALLENGE");
      assert.strictEqual(sentChallenge.payload.widgetId, WIDGET_ID_A);
      const { instanceId, challenge } = sentChallenge.payload;

      const validReady = createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: WIDGET_ID_A,
        instanceId,
        challenge,
      });

      // Pre-INIT events must be ignored completely
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
          clientMessageId: "770e8400-e29b-41d4-a716-446655440222",
          message: "Before init!",
        })
      );
      assert.strictEqual(inst.lastBridgeAction, null);

      // 2. Wrong origin rejected
      harness.sendFromIframe("https://evil.example", iframe.contentWindow, validReady);
      assert.strictEqual(inst.bridgeInitialized, false);

      // 3. Wrong source rejected
      harness.sendFromIframe(WIDGET_ORIGIN, { fakeWindow: true }, validReady);
      assert.strictEqual(inst.bridgeInitialized, false);

      // 4 & 5. Unknown event / malformed envelope / secret fields rejected
      harness.sendFromIframe(WIDGET_ORIGIN, iframe.contentWindow, {
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "UNKNOWN_EVENT",
        payload: {},
      });
      harness.sendFromIframe(WIDGET_ORIGIN, iframe.contentWindow, {
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_READY",
        payload: { widgetId: WIDGET_ID_A, instanceId, challenge, token: "leak" },
      });
      assert.strictEqual(inst.bridgeInitialized, false);

      // 6. Wrong widgetId rejected
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_B,
          instanceId,
          challenge,
        })
      );
      assert.strictEqual(inst.bridgeInitialized, false);

      // 7. Wrong instanceId rejected
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
          challenge,
        })
      );
      assert.strictEqual(inst.bridgeInitialized, false);

      // 8. Wrong challenge rejected
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId,
          challenge: "Z".repeat(32),
        })
      );
      assert.strictEqual(inst.bridgeInitialized, false);

      // 10. Valid READY succeeds once and sends AGENTDESK_INIT to exact targetOrigin
      const sentCountBeforeReady = harness.postedToIframe.length;
      harness.sendFromIframe(WIDGET_ORIGIN, iframe.contentWindow, validReady);
      assert.strictEqual(inst.bridgeInitialized, true);
      assert.strictEqual(shell.getAttribute("data-bridge-initialized"), "true");
      assert.strictEqual(harness.postedToIframe.length, sentCountBeforeReady + 1);

      const initFrame = harness.postedToIframe[harness.postedToIframe.length - 1];
      assert.strictEqual(initFrame.targetOrigin, WIDGET_ORIGIN);
      assert.deepStrictEqual(clonePlain(initFrame.data), {
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_INIT",
        payload: {
          widgetId: WIDGET_ID_A,
          instanceId,
          isOpen: false,
        },
      });

      // 11. Duplicate READY must be ignored (no second AGENTDESK_INIT)
      harness.sendFromIframe(WIDGET_ORIGIN, iframe.contentWindow, validReady);
      assert.strictEqual(harness.postedToIframe.length, sentCountBeforeReady + 1);

      // 9. Expired challenge (> 10s) after a fresh reload is rejected
      iframe.dispatchEvent({ type: "load" });
      const reloadChallenge = (
        harness.postedToIframe[harness.postedToIframe.length - 1].data as {
          payload: { instanceId: string; challenge: string };
        }
      ).payload;
      assert.notStrictEqual(reloadChallenge.instanceId, instanceId);
      assert.notStrictEqual(reloadChallenge.challenge, challenge);

      harness.advanceTime(10_500);
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: reloadChallenge.instanceId,
          challenge: reloadChallenge.challenge,
        })
      );
      assert.strictEqual(inst.bridgeInitialized, false);

      // 12. Old generation READY rejected on newer generation
      iframe.dispatchEvent({ type: "load" });
      const gen3 = (
        harness.postedToIframe[harness.postedToIframe.length - 1].data as {
          payload: { instanceId: string; challenge: string };
        }
      ).payload;
      assert.notStrictEqual(gen3.instanceId, reloadChallenge.instanceId);
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframe.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: reloadChallenge.instanceId,
          challenge: reloadChallenge.challenge,
        })
      );
      assert.strictEqual(inst.bridgeInitialized, false);

      harness.clearAllTimers();
    });
  });

  describe("Iframe-Side Bridge Controller & Shell Security", () => {
    test("1-12: origin/source checks, disabled state when unverified, challenge -> READY -> INIT, replay rejection, and pre-INIT blocks", () => {
      // 4 & 5. Null or missing verifiedParentOrigin disables bridge completely
      const disabledWin = createFakeIframeWindow();
      const disabledCtrl = createIframeBridgeController({
        widgetId: WIDGET_ID_A,
        verifiedParentOrigin: null,
        chatEnabled: true,
        windowTarget: disabledWin.win,
      });
      const unmountDisabled = disabledCtrl.mount();
      assert.strictEqual(disabledCtrl.getSnapshot().bridgeStatus, "disabled");
      assert.strictEqual(disabledWin.getListenerCount(), 0);
      assert.strictEqual(disabledCtrl.clearConversation(), false);
      unmountDisabled();

      // SSR shell fails closed without verifiedParentOrigin
      const unavailableHtml = renderToStaticMarkup(
        React.createElement(PublicWidgetEmbedShell, {
          widgetId: WIDGET_ID_A,
          verifiedParentOrigin: null,
        })
      );
      assert.ok(unavailableHtml.includes('data-bridge-status="disabled"'));
      assert.ok(unavailableHtml.includes('data-testid="widget-embed-unavailable"'));

      // Active iframe bridge
      const fakeWin = createFakeIframeWindow(PARENT_ORIGIN);
      let replyReceived: unknown = null;
      let errorReceived: unknown = null;
      const ctrl = createIframeBridgeController({
        widgetId: WIDGET_ID_A,
        verifiedParentOrigin: PARENT_ORIGIN,
        businessName: "Apex Clinic",
        greeting: "Hello!",
        languagePriority: ["en", "ur"],
        chatEnabled: true,
        windowTarget: fakeWin.win,
        onChatReply: (r) => {
          replyReceived = r;
        },
        onChatError: (e) => {
          errorReceived = e;
        },
      });
      const unmount = ctrl.mount();
      assert.strictEqual(ctrl.getSnapshot().bridgeStatus, "awaiting_challenge");
      assert.strictEqual(fakeWin.getListenerCount(), 1);

      const challenge = "AbCdEfGhIjKlMnOpQrStUvWxYz123456";
      const instanceId = "111e8400-e29b-41d4-a716-446655440000";
      const challengeMsg = createBridgeEnvelope("AGENTDESK_CHALLENGE", {
        widgetId: WIDGET_ID_A,
        instanceId,
        challenge,
      });

      // 2. Wrong parent origin rejected
      fakeWin.dispatchParentMessage("https://attacker.example", fakeWin.parentObj, challengeMsg);
      assert.strictEqual(fakeWin.postedToParent.length, 0);

      // 3. Wrong event.source rejected
      fakeWin.dispatchParentMessage(PARENT_ORIGIN, { fakeParent: true }, challengeMsg);
      assert.strictEqual(fakeWin.postedToParent.length, 0);

      // 9. Normal events before INIT are rejected, and outbound sendMessage before INIT returns false
      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true })
      );
      assert.strictEqual(ctrl.getSnapshot().isOpen, false);
      assert.strictEqual(
        ctrl.sendMessage("222e8400-e29b-41d4-a716-446655440000", "Early msg"),
        false
      );

      // 6. Valid challenge produces AGENTDESK_READY strictly targeting PARENT_ORIGIN
      fakeWin.dispatchParentMessage(PARENT_ORIGIN, fakeWin.parentObj, challengeMsg);
      assert.strictEqual(ctrl.getSnapshot().bridgeStatus, "awaiting_init");
      assert.strictEqual(fakeWin.postedToParent.length, 1);
      assert.strictEqual(fakeWin.postedToParent[0].targetOrigin, PARENT_ORIGIN);
      assert.deepStrictEqual(fakeWin.postedToParent[0].data, {
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_READY",
        payload: {
          widgetId: WIDGET_ID_A,
          instanceId,
          challenge,
        },
      });

      // 8. Matching INIT transitions client to initialized & syncs isOpen
      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_INIT", {
          widgetId: WIDGET_ID_A,
          instanceId,
          isOpen: true,
        })
      );
      assert.strictEqual(ctrl.getSnapshot().bridgeStatus, "initialized");
      assert.strictEqual(ctrl.getSnapshot().isInitialized, true);
      assert.strictEqual(ctrl.getSnapshot().isOpen, true);

      // 7. Replayed challenge rejected after initialization
      const readyCountAfterInit = fakeWin.postedToParent.length;
      fakeWin.dispatchParentMessage(PARENT_ORIGIN, fakeWin.parentObj, challengeMsg);
      assert.strictEqual(fakeWin.postedToParent.length, readyCountAfterInit);

      // 10. OPEN/CLOSE transitions update state
      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_CLOSE", { isOpen: false })
      );
      assert.strictEqual(ctrl.getSnapshot().isOpen, false);
      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true })
      );
      assert.strictEqual(ctrl.getSnapshot().isOpen, true);

      // CHAT_REPLY and CHAT_ERROR validate & deliver safely
      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_CHAT_REPLY", {
          clientMessageId: "333e8400-e29b-41d4-a716-446655440000",
          conversationId: "444e8400-e29b-41d4-a716-446655440000",
          message: {
            id: "555e8400-e29b-41d4-a716-446655440000",
            role: "assistant",
            content: "Here are our clinic hours.",
            createdAt: "2026-12-01T12:00:00Z",
          },
        })
      );
      assert.ok(replyReceived);

      fakeWin.dispatchParentMessage(
        PARENT_ORIGIN,
        fakeWin.parentObj,
        createBridgeEnvelope("AGENTDESK_CHAT_ERROR", {
          clientMessageId: null,
          code: "RATE_LIMITED",
          message: "Please wait before sending again.",
          retryable: true,
        })
      );
      assert.ok(errorReceived);

      // 11 & 12. Malformed & secret-bearing frames rejected
      fakeWin.dispatchParentMessage(PARENT_ORIGIN, fakeWin.parentObj, {
        source: WIDGET_BRIDGE_SOURCE,
        version: WIDGET_BRIDGE_VERSION,
        type: "AGENTDESK_CLOSE",
        payload: { isOpen: false, jwt: "should-not-accept" },
      });
      assert.strictEqual(ctrl.getSnapshot().isOpen, true);

      // Outbound SEND_MESSAGE works after init using explicit targetOrigin
      const sent = ctrl.sendMessage("666e8400-e29b-41d4-a716-446655440000", "Hello!");
      assert.strictEqual(sent, true);
      assert.strictEqual(
        fakeWin.postedToParent[fakeWin.postedToParent.length - 1].targetOrigin,
        PARENT_ORIGIN
      );

      unmount();
      assert.strictEqual(fakeWin.getListenerCount(), 0);
    });
  });

  describe("Lifecycle: Open/Close Synchronization, Reloads & Multi-Widget Isolation", () => {
    test("1-7: handles open/close before & after INIT, focus restore on CLOSE_REQUEST, persistent iframe, and isolated multi-widget instances", async () => {
      const scriptBody = await (await getWidgetLoaderRoute()).text();
      const harness = createParentRuntimeHarness();

      harness.mountLoader(scriptBody, WIDGET_ID_A);
      harness.mountLoader(scriptBody, WIDGET_ID_B);
      assert.strictEqual(harness.documentObj.body.children.length, 2);
      assert.strictEqual(harness.getMessageListenerCount(), 2);

      const shadowA = harness.documentObj.body.children[0].shadowRoot!;
      const launcherA = shadowA.findByClass("adw-launcher")!;
      const panelA = shadowA.findByClass("adw-panel")!;
      const iframeA = shadowA.findByTag("iframe")!;
      const instA = harness.getRegistryInstance(WIDGET_ID_A)!;

      const shadowB = harness.documentObj.body.children[1].shadowRoot!;
      const iframeB = shadowB.findByTag("iframe")!;
      const instB = harness.getRegistryInstance(WIDGET_ID_B)!;

      // 3 & 4. Panel opened then closed before handshake completes; final pre-handshake open state synced in INIT
      launcherA.dispatchEvent({ type: "click" });
      assert.strictEqual(panelA.getAttribute("data-open"), "true");
      launcherA.dispatchEvent({ type: "click" });
      assert.strictEqual(panelA.getAttribute("data-open"), "false");
      launcherA.dispatchEvent({ type: "click" });
      assert.strictEqual(panelA.getAttribute("data-open"), "true");

      // Load both iframes
      iframeA.dispatchEvent({ type: "load" });
      iframeB.dispatchEvent({ type: "load" });

      const chA = (harness.postedToIframe[0].data as { payload: { instanceId: string; challenge: string } }).payload;
      const chB = (harness.postedToIframe[1].data as { payload: { instanceId: string; challenge: string } }).payload;
      assert.notStrictEqual(chA.instanceId, chB.instanceId);

      // 7. Cross-widget isolation: iframeB sending widget A's challenge/READY must be rejected
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframeB.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: chA.instanceId,
          challenge: chA.challenge,
        })
      );
      assert.strictEqual(instA.bridgeInitialized, false);
      assert.strictEqual(instB.bridgeInitialized, false);

      // Complete handshake for widget A; INIT reflects pre-handshake isOpen: true!
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframeA.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: chA.instanceId,
          challenge: chA.challenge,
        })
      );
      assert.strictEqual(instA.bridgeInitialized, true);
      assert.strictEqual(instB.bridgeInitialized, false);

      const initA = harness.postedToIframe[harness.postedToIframe.length - 1].data as {
        type: string;
        payload: { isOpen: boolean };
      };
      assert.strictEqual(initA.type, "AGENTDESK_INIT");
      assert.strictEqual(initA.payload.isOpen, true);

      // 5. AGENTDESK_CLOSE_REQUEST from iframeA closes panelA, restores focus to launcherA, and sends AGENTDESK_CLOSE
      const beforeCloseCount = harness.postedToIframe.length;
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframeA.contentWindow,
        createBridgeEnvelope("AGENTDESK_CLOSE_REQUEST", {})
      );
      assert.strictEqual(panelA.getAttribute("data-open"), "false");
      assert.strictEqual(harness.getActiveElement(), launcherA);
      assert.strictEqual(harness.postedToIframe.length, beforeCloseCount + 1);
      assert.deepStrictEqual(
        clonePlain(harness.postedToIframe[harness.postedToIframe.length - 1].data),
        createBridgeEnvelope("AGENTDESK_CLOSE", { isOpen: false })
      );

      // 6. Reopening does not recreate iframe or re-run challenge handshake
      const genBeforeReopen = instA.generation;
      launcherA.dispatchEvent({ type: "click" });
      assert.strictEqual(shadowA.findByTag("iframe"), iframeA);
      assert.strictEqual(instA.generation, genBeforeReopen);
      assert.deepStrictEqual(
        clonePlain(harness.postedToIframe[harness.postedToIframe.length - 1].data),
        createBridgeEnvelope("AGENTDESK_OPEN", { isOpen: true })
      );

      // 1 & 2. Iframe reload issues fresh challenge/instanceId and invalidates old instance messages
      iframeA.dispatchEvent({ type: "load" });
      assert.strictEqual(instA.generation, Number(genBeforeReopen) + 1);
      assert.strictEqual(instA.bridgeInitialized, false);
      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframeA.contentWindow,
        createBridgeEnvelope("AGENTDESK_CLOSE_REQUEST", {})
      );
      assert.strictEqual(panelA.getAttribute("data-open"), "true");

      // Clean dispose clears listeners
      (instA.dispose as () => void)();
      assert.strictEqual(harness.getMessageListenerCount(), 1);
      (instB.dispose as () => void)();
      assert.strictEqual(harness.getMessageListenerCount(), 0);

      harness.clearAllTimers();
    });

    test("8. Opening panel after hidden-iframe challenge retry expiry initiates a fresh handshake cleanly", async () => {
      const scriptBody = await (await getWidgetLoaderRoute()).text();
      const harness = createParentRuntimeHarness();

      harness.mountLoader(scriptBody, WIDGET_ID_A);
      const shadowA = harness.documentObj.body.children[0].shadowRoot!;
      const launcherA = shadowA.findByClass("adw-launcher")!;
      const panelA = shadowA.findByClass("adw-panel")!;
      const iframeA = shadowA.findByTag("iframe")!;
      const instA = harness.getRegistryInstance(WIDGET_ID_A)!;

      // Load while closed; simulate throttled iframe missing all initial retries (>10s)
      iframeA.dispatchEvent({ type: "load" });
      assert.strictEqual(instA.bridgeInitialized, false);
      const initialPosts = harness.postedToIframe.length;
      assert.ok(initialPosts >= 1);

      harness.advanceTime(11_000);
      assert.strictEqual(instA.bridgeInitialized, false);

      // Opening launcher triggers a fresh AGENTDESK_CHALLENGE with new instanceId/challenge
      launcherA.dispatchEvent({ type: "click" });
      assert.strictEqual(panelA.getAttribute("data-open"), "true");
      assert.ok(harness.postedToIframe.length > initialPosts);

      const freshChallenge = harness.postedToIframe[harness.postedToIframe.length - 1].data as {
        type: string;
        payload: { widgetId: string; instanceId: string; challenge: string };
      };
      assert.strictEqual(freshChallenge.type, "AGENTDESK_CHALLENGE");

      harness.sendFromIframe(
        WIDGET_ORIGIN,
        iframeA.contentWindow,
        createBridgeEnvelope("AGENTDESK_READY", {
          widgetId: WIDGET_ID_A,
          instanceId: freshChallenge.payload.instanceId,
          challenge: freshChallenge.payload.challenge,
        })
      );
      assert.strictEqual(instA.bridgeInitialized, true);
      const initMsg = harness.postedToIframe[harness.postedToIframe.length - 1].data as {
        type: string;
        payload: { isOpen: boolean };
      };
      assert.strictEqual(initMsg.type, "AGENTDESK_INIT");
      assert.strictEqual(initMsg.payload.isOpen, true);

      (instA.dispose as () => void)();
      harness.clearAllTimers();
    });
  });
});
