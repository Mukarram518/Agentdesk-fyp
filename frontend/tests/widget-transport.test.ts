import test, { describe } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

import { GET as getWidgetLoaderRoute } from "../app/(widget)/widget-loader.js/route";
import { buildWidgetLoaderScript } from "../lib/widget/loader-script";
import {
  createBridgeEnvelope,
  type ParentChatErrorPayload,
  type ParentChatReplyPayload,
  type WidgetBridgeErrorCode,
} from "../lib/widget/bridge-protocol";
import {
  type BridgeWindowAdapter,
  createIframeBridgeController,
} from "../lib/widget/use-widget-bridge";

const WIDGET_ID_A = "550e8400-e29b-41d4-a716-446655440000";
const WIDGET_ID_B = "660e8400-e29b-41d4-a716-446655440111";
const PARENT_ORIGIN = "https://merchant.example.com";
const SCRIPT_ORIGIN = "https://widget.agentdesk.example";
const API_BASE_URL = "https://api.agentdesk.example";

function clonePlain<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function flushMicrotasks(): Promise<void> {
  return new Promise((resolve) => {
    setImmediate(resolve);
  });
}

interface RecordedFetchCall {
  url: string;
  method: string;
  credentials: string | undefined;
  cache: string | undefined;
  headers: Record<string, string>;
  body: Record<string, unknown> | null;
  signal: AbortSignal | undefined;
}

interface MockResponseInit {
  status: number;
  headers?: Record<string, string>;
  body?: unknown;
  rawTextJsonError?: boolean;
}

function createMockFetchResponse(init: MockResponseInit) {
  const headerMap = new Map<string, string>();
  for (const [k, v] of Object.entries(init.headers ?? {})) {
    headerMap.set(k.toLowerCase(), v);
  }
  return {
    ok: init.status >= 200 && init.status < 300,
    status: init.status,
    headers: {
      get: (name: string) => headerMap.get(name.toLowerCase()) ?? null,
    },
    json: async () => {
      if (init.rawTextJsonError) {
        throw new SyntaxError("Unexpected token < in JSON");
      }
      return init.body;
    },
  };
}

class DomNode {
  tagName: string;
  parentNode: DomNode | null = null;
  children: DomNode[] = [];
  attributes = new Map<string, string>();
  listeners = new Map<string, Array<(event: Record<string, unknown>) => void>>();
  shadowRoot: DomNode | null = null;
  contentWindow: { postMessage: (data: unknown, targetOrigin: string) => void } | null = null;
  id = "";
  className = "";
  src = "";
  hidden = false;
  textContent = "";
  referrerPolicy = "";
  type = "";
  title = "";

  constructor(tagName: string) {
    this.tagName = tagName.toLowerCase();
  }

  appendChild<T extends DomNode>(child: T): T {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  removeChild<T extends DomNode>(child: T): T {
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

  attachShadow(): DomNode {
    const root = new DomNode("#shadow-root");
    this.shadowRoot = root;
    return root;
  }

  focus(): void {}

  findAll(predicate: (n: DomNode) => boolean): DomNode[] {
    const out: DomNode[] = [];
    for (const ch of this.children) {
      if (predicate(ch)) out.push(ch);
      out.push(...ch.findAll(predicate));
    }
    return out;
  }

  findByTag(tag: string): DomNode | undefined {
    return this.findAll((n) => n.tagName === tag.toLowerCase())[0];
  }
}

interface TransportHarness {
  fetchCalls: RecordedFetchCall[];
  postedToIframe: Array<{ data: unknown; targetOrigin: string }>;
  documentObj: {
    body: DomNode;
    currentScript: DomNode | null;
  };
  windowObj: Record<string, unknown>;
  advanceTime: (ms: number) => void;
  setFetchImpl: (fn: (call: RecordedFetchCall) => Promise<unknown>) => void;
  mountAndHandshake: (
    scriptBody: string,
    widgetId: string,
    extraAttrs?: Record<string, string>
  ) => {
    iframe: DomNode;
    instance: Record<string, unknown>;
    sendAction: (envelope: unknown) => void;
  };
  getMessagesOfType: <T>(type: string) => T[];
  clearTimers: () => void;
}

function createTransportHarness(
  fetchHandler: (call: RecordedFetchCall) => Promise<unknown>
): TransportHarness {
  let currentFetch = fetchHandler;
  let nowMs = 1_700_000_000_000;
  let nextTimerId = 1;
  const timers = new Map<number, { fireAt: number; fn: () => void }>();

  class FakeDate extends Date {
    constructor(value?: string | number | Date) {
      if (value === undefined) super(nowMs);
      else super(value);
    }
    static now(): number {
      return nowMs;
    }
  }

  const fetchCalls: RecordedFetchCall[] = [];
  const postedToIframe: Array<{ data: unknown; targetOrigin: string }> = [];
  const winListeners = new Map<string, Array<(ev: unknown) => void>>();

  const body = new DomNode("body");
  const docEl = new DomNode("html");
  docEl.appendChild(body);

  const documentObj = {
    readyState: "complete",
    body,
    documentElement: docEl,
    currentScript: null as DomNode | null,
    createElement: (tag: string) => new DomNode(tag),
    createElementNS: (_ns: string, tag: string) => new DomNode(tag),
    addEventListener: () => {},
    removeEventListener: () => {},
  };

  const mockFetch = (rawUrl: string, rawInit: Record<string, unknown> = {}) => {
    const rawHeaders = (rawInit.headers as Record<string, string> | undefined) ?? {};
    const parsedBody =
      typeof rawInit.body === "string"
        ? (JSON.parse(rawInit.body) as Record<string, unknown>)
        : null;
    const call: RecordedFetchCall = {
      url: rawUrl,
      method: String(rawInit.method ?? "GET"),
      credentials: rawInit.credentials as string | undefined,
      cache: rawInit.cache as string | undefined,
      headers: { ...rawHeaders },
      body: parsedBody,
      signal: rawInit.signal as AbortSignal | undefined,
    };
    fetchCalls.push(call);
    return Promise.resolve(currentFetch(call)).then((resp: unknown) => {
      const r = resp as {
        ok: boolean;
        status: number;
        headers: { get: (n: string) => string | null };
        json: () => Promise<unknown>;
      };
      if (!r || typeof r.json !== "function") {
        return resp;
      }
      return {
        ok: r.ok,
        status: r.status,
        headers: r.headers,
        json: async () => toVmValue(await r.json()),
      };
    });
  };

  const windowObj: Record<string, unknown> = {
    location: { origin: PARENT_ORIGIN, href: `${PARENT_ORIGIN}/pricing` },
    crypto: globalThis.crypto,
    fetch: mockFetch,
    addEventListener: (type: string, fn: (ev: unknown) => void) => {
      const list = winListeners.get(type) ?? [];
      list.push(fn);
      winListeners.set(type, list);
    },
    removeEventListener: (type: string, fn: (ev: unknown) => void) => {
      const list = winListeners.get(type) ?? [];
      winListeners.set(
        type,
        list.filter((entry) => entry !== fn)
      );
    },
  };

  const vmContext = vm.createContext({
    window: windowObj,
    document: documentObj,
    crypto: globalThis.crypto,
    fetch: mockFetch,
    URL,
    Date: FakeDate,
    TextEncoder,
    AbortController,
    setTimeout: (fn: () => void, delayMs = 0) => {
      const id = nextTimerId++;
      timers.set(id, { fireAt: nowMs + Number(delayMs), fn });
      return id;
    },
    clearTimeout: (id: number) => {
      timers.delete(id);
    },
  });

  const vmJsonParse = vm.runInContext("(s) => JSON.parse(s)", vmContext) as (
    s: string
  ) => unknown;

  function toVmValue(value: unknown): unknown {
    if (value === undefined) {
      return undefined;
    }
    return vmJsonParse(JSON.stringify(value));
  }

  function sendFromIframe(origin: string, source: unknown, data: unknown) {
    const vmData = toVmValue(data);
    for (const fn of [...(winListeners.get("message") ?? [])]) {
      fn({ origin, source, data: vmData });
    }
  }

  function advanceTime(ms: number): void {
    nowMs += ms;
    let progressed = true;
    while (progressed) {
      progressed = false;
      for (const [id, item] of [...timers.entries()]) {
        if (item.fireAt <= nowMs) {
          timers.delete(id);
          item.fn();
          progressed = true;
        }
      }
    }
  }

  function mountAndHandshake(
    scriptBody: string,
    widgetId: string,
    extraAttrs: Record<string, string> = {}
  ) {
    const tag = new DomNode("script");
    tag.setAttribute("src", `${SCRIPT_ORIGIN}/widget-loader.js`);
    tag.setAttribute("data-widget-id", widgetId);
    for (const [k, v] of Object.entries(extraAttrs)) {
      tag.setAttribute(k, v);
    }

    documentObj.currentScript = tag;
    try {
      vm.runInContext(scriptBody, vmContext);
    } finally {
      documentObj.currentScript = null;
    }

    const host = body.children[body.children.length - 1];
    const iframe = host.shadowRoot!.findByTag("iframe")!;
    const cw = {
      postMessage: (data: unknown, targetOrigin: string) => {
        postedToIframe.push({ data, targetOrigin });
      },
    };
    iframe.contentWindow = cw;
    iframe.dispatchEvent({ type: "load" });

    const chMsg = postedToIframe[postedToIframe.length - 1].data as {
      type: string;
      payload: { widgetId: string; instanceId: string; challenge: string };
    };
    assert.strictEqual(chMsg.type, "AGENTDESK_CHALLENGE");

    sendFromIframe(
      SCRIPT_ORIGIN,
      cw,
      createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: chMsg.payload.widgetId,
        instanceId: chMsg.payload.instanceId,
        challenge: chMsg.payload.challenge,
      })
    );

    const initMsg = postedToIframe[postedToIframe.length - 1].data as { type: string };
    assert.strictEqual(initMsg.type, "AGENTDESK_INIT");

    const reg = windowObj[Symbol.for("agentdesk.widget.registry.v1") as unknown as string] as Map<
      string,
      Record<string, unknown>
    >;
    const instance = reg.get(widgetId.toLowerCase())!;

    return {
      iframe,
      instance,
      sendAction: (envelope: unknown) => {
        sendFromIframe(SCRIPT_ORIGIN, cw, envelope);
      },
    };
  }

  return {
    fetchCalls,
    postedToIframe,
    documentObj,
    windowObj,
    advanceTime,
    setFetchImpl: (fn) => {
      currentFetch = fn;
    },
    mountAndHandshake,
    getMessagesOfType<T>(type: string): T[] {
      return postedToIframe
        .map((m) => clonePlain(m.data) as { type: string; payload: T })
        .filter((m) => m.type === type)
        .map((m) => m.payload);
    },
    clearTimers: () => timers.clear(),
  };
}

describe("Phase 7B.3.3: Parent-Loader Session & Chat API Transport", () => {
  test("1, 4, 5, 13: creates & reuses session, sends exact backend payloads, preserves conversationId, and never exposes JWT", async () => {
    const SECRET_JWT = "jwt.header.payload.signature-secret-token";
    const CONV_1 = "111e8400-e29b-41d4-a716-446655440000";
    const MSG_ID_1 = "222e8400-e29b-41d4-a716-446655440001";
    const MSG_ID_2 = "222e8400-e29b-41d4-a716-446655440002";
    const REPLY_ID_1 = "333e8400-e29b-41d4-a716-446655440001";
    const REPLY_ID_2 = "333e8400-e29b-41d4-a716-446655440002";

    let sessionCalls = 0;
    let messageCalls = 0;
    const harness = createTransportHarness(async (call) => {
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        sessionCalls++;
        return createMockFetchResponse({
          status: 200,
          body: {
            token: SECRET_JWT,
            expires_at: new Date(1_700_000_000_000 + 900_000).toISOString(),
          },
        });
      }
      if (call.url.endsWith("/api/v1/chat/messages")) {
        messageCalls++;
        return createMockFetchResponse({
          status: 200,
          body: {
            conversation_id: CONV_1,
            message: {
              id: messageCalls === 1 ? REPLY_ID_1 : REPLY_ID_2,
              role: "assistant",
              content: messageCalls === 1 ? "Assalam-o-Alaikum! How can I help?" : "We are open 9am-6pm.",
              created_at: "2026-12-01T12:00:00Z",
            },
          },
        });
      }
      throw new Error(`Unexpected URL ${call.url}`);
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A, {
      "data-api-url": "https://attacker.example",
    });

    // Turn 1: triggers session acquisition + turn 1 chat
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_ID_1,
        message: "Assalam-o-Alaikum",
      })
    );
    await flushMicrotasks();

    assert.strictEqual(sessionCalls, 1);
    assert.strictEqual(messageCalls, 1);

    const sessReq = harness.fetchCalls[0];
    assert.strictEqual(sessReq.url, `${API_BASE_URL}/api/v1/chat/widget/session`);
    assert.strictEqual(sessReq.method, "POST");
    assert.strictEqual(sessReq.credentials, "omit");
    assert.strictEqual(sessReq.cache, "no-store");
    assert.strictEqual(sessReq.headers.Origin, undefined);
    assert.strictEqual(sessReq.headers.origin, undefined);
    assert.deepStrictEqual(sessReq.body, { public_widget_id: WIDGET_ID_A });

    const msg1Req = harness.fetchCalls[1];
    assert.strictEqual(msg1Req.url, `${API_BASE_URL}/api/v1/chat/messages`);
    assert.strictEqual(msg1Req.credentials, "omit");
    assert.strictEqual(msg1Req.cache, "no-store");
    assert.strictEqual(msg1Req.headers["X-Widget-Token"], SECRET_JWT);
    assert.strictEqual(msg1Req.headers.Origin, undefined);
    assert.deepStrictEqual(msg1Req.body, {
      conversation_id: null,
      message: "Assalam-o-Alaikum",
      request_id: MSG_ID_1,
    });

    // Turn 2: reuses valid in-memory session & preserves conversation_id
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_ID_2,
        message: "What are your hours?",
      })
    );
    await flushMicrotasks();

    assert.strictEqual(sessionCalls, 1, "Valid session token should be reused");
    assert.strictEqual(messageCalls, 2);

    const msg2Req = harness.fetchCalls[2];
    assert.strictEqual(msg2Req.headers["X-Widget-Token"], SECRET_JWT);
    assert.deepStrictEqual(msg2Req.body, {
      conversation_id: CONV_1,
      message: "What are your hours?",
      request_id: MSG_ID_2,
    });

    const replies = harness.getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY");
    assert.strictEqual(replies.length, 2);
    assert.deepStrictEqual(replies[0], {
      clientMessageId: MSG_ID_1,
      conversationId: CONV_1,
      message: {
        id: REPLY_ID_1,
        role: "assistant",
        content: "Assalam-o-Alaikum! How can I help?",
        createdAt: "2026-12-01T12:00:00Z",
      },
    });
    assert.strictEqual(replies[1].clientMessageId, MSG_ID_2);
    assert.strictEqual(replies[1].conversationId, CONV_1);

    // 13. Confirm JWT NEVER appears in postMessage frames, instance registry, window, or DOM attributes
    const seen = new WeakSet<object>();
    const safeStringify = (input: unknown): string =>
      JSON.stringify(input, (_key, val: unknown) => {
        if (typeof val === "object" && val !== null) {
          if (seen.has(val)) return "[Circular]";
          seen.add(val);
        }
        return val;
      });
    const serializedBridge = JSON.stringify(harness.postedToIframe);
    const serializedInstance = safeStringify(widget.instance);
    const serializedWindow = safeStringify(harness.windowObj);
    assert.ok(!serializedBridge.includes(SECRET_JWT));
    assert.ok(!serializedInstance.includes(SECRET_JWT));
    assert.ok(!serializedWindow.includes(SECRET_JWT));
    assert.strictEqual(Object.prototype.hasOwnProperty.call(widget.instance, "token"), false);
    assert.strictEqual(Object.prototype.hasOwnProperty.call(widget.instance, "session"), false);
    assert.strictEqual(
      Object.prototype.hasOwnProperty.call(widget.instance, "activeChallenge"),
      false
    );
    assert.strictEqual(sessReq.headers["X-Widget-Token"], undefined);
    assert.strictEqual(harness.documentObj.body.children[0].attributes.get("data-token"), undefined);

    harness.clearTimers();
  });

  test("2 & 3: session failure recovers cleanly and expired/401 tokens refresh safely once", async () => {
    const TOKEN_1 = "jwt.token.first";
    const TOKEN_2 = "jwt.token.second";
    const TOKEN_3 = "jwt.token.third";
    const CONV_1 = "444e8400-e29b-41d4-a716-446655440000";
    const MSG_ID_1 = "555e8400-e29b-41d4-a716-446655440001";
    const MSG_ID_2 = "555e8400-e29b-41d4-a716-446655440002";

    let nowOffset = 0;
    let phase: "session_down" | "session_ok" | "expire_on_401" | "always_401" = "session_down";
    let issuedCount = 0;

    const harness = createTransportHarness(async (call) => {
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        if (phase === "session_down") {
          return createMockFetchResponse({ status: 503, headers: { "Retry-After": "4" } });
        }
        issuedCount++;
        const tok = issuedCount === 1 ? TOKEN_1 : issuedCount === 2 ? TOKEN_2 : TOKEN_3;
        return createMockFetchResponse({
          status: 200,
          body: {
            token: tok,
            expires_at: new Date(1_700_000_000_000 + nowOffset + 120_000).toISOString(),
          },
        });
      }

      if (call.url.endsWith("/api/v1/chat/messages")) {
        const sentTok = call.headers["X-Widget-Token"];
        if (phase === "expire_on_401" && sentTok === TOKEN_2) {
          return createMockFetchResponse({ status: 401 });
        }
        if (phase === "always_401") {
          return createMockFetchResponse({ status: 401 });
        }
        return createMockFetchResponse({
          status: 200,
          body: {
            conversation_id: CONV_1,
            message: {
              id: "666e8400-e29b-41d4-a716-446655440001",
              role: "assistant",
              content: "Recovered cleanly.",
              created_at: "2026-12-01T12:01:00Z",
            },
          },
        });
      }
      throw new Error(`Unexpected URL ${call.url}`);
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);

    // 2. Session creation fails with 503 -> emits retryable UNAVAILABLE
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_ID_1,
        message: "Hello?",
      })
    );
    await flushMicrotasks();

    let errors = harness.getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR");
    assert.strictEqual(errors.length, 1);
    assert.strictEqual(errors[0].code, "UNAVAILABLE");
    assert.strictEqual(errors[0].retryable, true);
    assert.strictEqual(errors[0].clientMessageId, MSG_ID_1);

    // Recover and retry with same clientMessageId
    phase = "session_ok";
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_ID_1 })
    );
    await flushMicrotasks();
    assert.strictEqual(issuedCount, 1);
    assert.strictEqual(
      harness.getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY").length,
      1
    );

    // 3a. Advance clock past expiry buffer -> refreshes proactively and gets TOKEN_2,
    // then backend rejects TOKEN_2 with 401 -> refreshes once to TOKEN_3 and completes!
    nowOffset = 130_000;
    harness.advanceTime(130_000);
    phase = "expire_on_401";

    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_ID_2,
        message: "Turn 2 after expiry",
      })
    );
    await flushMicrotasks();
    assert.strictEqual(issuedCount, 3);

    const lastMsgCall = harness.fetchCalls[harness.fetchCalls.length - 1];
    assert.strictEqual(lastMsgCall.headers["X-Widget-Token"], TOKEN_3);
    assert.strictEqual(lastMsgCall.body?.request_id, MSG_ID_2);
    const sessionCalls = harness.fetchCalls.filter((c) =>
      c.url.endsWith("/api/v1/chat/widget/session")
    );
    assert.strictEqual(sessionCalls.length, 4);
    assert.strictEqual(sessionCalls[0].headers["X-Widget-Token"], undefined);
    assert.strictEqual(sessionCalls[1].headers["X-Widget-Token"], undefined);
    assert.strictEqual(sessionCalls[2].headers["X-Widget-Token"], TOKEN_1);
    assert.strictEqual(sessionCalls[3].headers["X-Widget-Token"], TOKEN_2);
    assert.strictEqual(
      harness.getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY").length,
      2
    );

    // 3b. Double 401 stops after 1 refresh attempt and reports UNAUTHORIZED
    phase = "always_401";
    const MSG_ID_3 = "555e8400-e29b-41d4-a716-446655440003";
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_ID_3,
        message: "Double 401",
      })
    );
    await flushMicrotasks();
    errors = harness.getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR");
    const lastErr = errors[errors.length - 1];
    assert.strictEqual(lastErr.code, "UNAUTHORIZED");
    assert.strictEqual(lastErr.clientMessageId, MSG_ID_3);
    assert.strictEqual(lastErr.retryable, true);

    harness.clearTimers();
  });

  test("6. Multiple widgets maintain isolated sessions, tokens, and conversations", async () => {
    const TOKEN_A = "jwt.widgetA.token";
    const TOKEN_B = "jwt.widgetB.token";
    const CONV_A = "aaaa8400-e29b-41d4-a716-446655440000";
    const CONV_B = "bbbb8400-e29b-41d4-a716-446655440000";
    const MSG_A = "aaaa8400-e29b-41d4-a716-446655440001";
    const MSG_B = "bbbb8400-e29b-41d4-a716-446655440001";

    const harness = createTransportHarness(async (call) => {
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        const wid = call.body?.public_widget_id;
        return createMockFetchResponse({
          status: 200,
          body: {
            token: wid === WIDGET_ID_A ? TOKEN_A : TOKEN_B,
            expires_at: new Date(1_700_000_000_000 + 600_000).toISOString(),
          },
        });
      }
      if (call.url.endsWith("/api/v1/chat/messages")) {
        const isA = call.headers["X-Widget-Token"] === TOKEN_A;
        return createMockFetchResponse({
          status: 200,
          body: {
            conversation_id: isA ? CONV_A : CONV_B,
            message: {
              id: "777e8400-e29b-41d4-a716-446655440001",
              role: "assistant",
              content: isA ? "Reply for A" : "Reply for B",
              created_at: "2026-12-01T12:00:00Z",
            },
          },
        });
      }
      throw new Error(`Unexpected URL ${call.url}`);
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widgetA = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);
    const widgetB = harness.mountAndHandshake(scriptBody, WIDGET_ID_B);

    widgetA.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_A,
        message: "Hi widget A",
      })
    );
    await flushMicrotasks();

    widgetB.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_B,
        message: "Hi widget B",
      })
    );
    await flushMicrotasks();

    // Send turn 2 to widget A and verify it uses CONV_A & TOKEN_A
    const MSG_A2 = "aaaa8400-e29b-41d4-a716-446655440002";
    widgetA.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_A2,
        message: "Follow-up A",
      })
    );
    await flushMicrotasks();

    const msgCalls = harness.fetchCalls.filter((c) => c.url.endsWith("/api/v1/chat/messages"));
    assert.strictEqual(msgCalls.length, 3);
    assert.strictEqual(msgCalls[0].headers["X-Widget-Token"], TOKEN_A);
    assert.strictEqual(msgCalls[1].headers["X-Widget-Token"], TOKEN_B);
    assert.strictEqual(msgCalls[1].body?.conversation_id, null);
    assert.strictEqual(msgCalls[2].headers["X-Widget-Token"], TOKEN_A);
    assert.strictEqual(msgCalls[2].body?.conversation_id, CONV_A);

    harness.clearTimers();
  });

  test("7, 8, 9: retry identity preservation, duplicate protection, ambiguous failure safety, and clear conversation", async () => {
    const TOKEN = "jwt.retry.token";
    const CONV_1 = "888e8400-e29b-41d4-a716-446655440001";
    const CONV_2 = "888e8400-e29b-41d4-a716-446655440002";
    const MSG_1 = "999e8400-e29b-41d4-a716-446655440001";
    const MSG_2 = "999e8400-e29b-41d4-a716-446655440002";
    const UNKNOWN_MSG = "999e8400-e29b-41d4-a716-446655440999";

    let pendingResolve: ((res: unknown) => void) | null = null;
    let mode: "hang" | "network_drop" | "conv1_ok" | "conv2_ok" = "hang";

    const harness = createTransportHarness(async (call) => {
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        return createMockFetchResponse({
          status: 200,
          body: { token: TOKEN, expires_at: new Date(1_700_000_000_000 + 600_000).toISOString() },
        });
      }
      if (mode === "hang") {
        return new Promise((resolve) => {
          pendingResolve = resolve;
        });
      }
      if (mode === "network_drop") {
        throw new TypeError("Failed to fetch");
      }
      return createMockFetchResponse({
        status: 200,
        body: {
          conversation_id: mode === "conv2_ok" ? CONV_2 : CONV_1,
          message: {
            id: "123e8400-e29b-41d4-a716-446655440010",
            role: "assistant",
            content: mode === "conv2_ok" ? "New thread reply" : "Idempotent reply",
            created_at: "2026-12-01T12:05:00Z",
          },
        },
      });
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);

    // 8a. Send MSG_1 while in_flight -> duplicate SEND & RETRY for MSG_1 are ignored (zero extra fetch!)
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_1,
        message: "Booking help",
      })
    );
    await flushMicrotasks();
    const beforeDupCalls = harness.fetchCalls.length;
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_1,
        message: "Booking help",
      })
    );
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_1 })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.fetchCalls.length, beforeDupCalls);

    // Concurrent DIFFERENT clientMessageId while MSG_1 is still in flight is safely blocked
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_2,
        message: "Second message",
      })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.fetchCalls.length, beforeDupCalls);
    const busyErr = harness.getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR");
    assert.strictEqual(busyErr[busyErr.length - 1].code, "RATE_LIMITED");
    assert.strictEqual(busyErr[busyErr.length - 1].retryable, true);

    // Finish MSG_1 as completed; re-sending or retrying completed MSG_1 re-emits cached reply without HTTP call
    pendingResolve!(
      createMockFetchResponse({
        status: 200,
        body: {
          conversation_id: CONV_1,
          message: {
            id: "123e8400-e29b-41d4-a716-446655440001",
            role: "assistant",
            content: "First reply",
            created_at: "2026-12-01T12:04:00Z",
          },
        },
      })
    );
    await flushMicrotasks();
    const afterCompleteCalls = harness.fetchCalls.length;
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_1 })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.fetchCalls.length, afterCompleteCalls);
    assert.strictEqual(
      harness.getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY").length,
      2
    );

    // 7. Ambiguous network drop on MSG_2: does NOT auto-retry blindly; manual retry reuses exact request_id + CONV_1
    mode = "network_drop";
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_2 })
    );
    await flushMicrotasks();
    const callsAfterDrop = harness.fetchCalls.length;
    const netErrors = harness.getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR");
    assert.strictEqual(netErrors[netErrors.length - 1].code, "NETWORK_ERROR");
    assert.strictEqual(netErrors[netErrors.length - 1].retryable, true);

    // Manual retry succeeds with identical request_id + CONV_1
    mode = "conv1_ok";
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_2 })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.fetchCalls.length, callsAfterDrop + 1);
    const retryBody = harness.fetchCalls[harness.fetchCalls.length - 1].body!;
    assert.strictEqual(retryBody.request_id, MSG_2);
    assert.strictEqual(retryBody.conversation_id, CONV_1);
    assert.strictEqual(retryBody.message, "Second message");

    // 7b. Unknown retry returns non-retryable INVALID_INPUT
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: UNKNOWN_MSG })
    );
    await flushMicrotasks();
    const unkErr = harness.getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR").pop()!;
    assert.strictEqual(unkErr.code, "INVALID_INPUT");
    assert.strictEqual(unkErr.retryable, false);

    // 9. CLEAR_CONVERSATION clears conversationId & pending requests without deleting server history;
    // subsequent send creates new conversation (conversation_id: null) using existing valid session!
    widget.sendAction(createBridgeEnvelope("AGENTDESK_CLEAR_CONVERSATION", {}));
    await flushMicrotasks();

    // Old request IDs cannot be retried after clearing conversation
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", { clientMessageId: MSG_2 })
    );
    await flushMicrotasks();
    const clearedRetryErr = harness
      .getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR")
      .pop()!;
    assert.strictEqual(clearedRetryErr.code, "INVALID_INPUT");
    assert.strictEqual(clearedRetryErr.retryable, false);

    mode = "conv2_ok";
    const MSG_3 = "999e8400-e29b-41d4-a716-446655440003";
    const sessionsBeforeNewConv = harness.fetchCalls.filter((c) =>
      c.url.endsWith("/widget/session")
    ).length;
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_3,
        message: "Fresh topic",
      })
    );
    await flushMicrotasks();

    const newThreadCall = harness.fetchCalls[harness.fetchCalls.length - 1];
    assert.strictEqual(newThreadCall.url, `${API_BASE_URL}/api/v1/chat/messages`);
    assert.strictEqual(newThreadCall.body?.conversation_id, null);
    assert.strictEqual(
      harness.fetchCalls.filter((c) => c.url.endsWith("/widget/session")).length,
      sessionsBeforeNewConv,
      "Valid unexpired session should still be reused after clearing conversation"
    );

    harness.clearTimers();
  });

  test("10 & 11: maps every error code safely without detail leaks and handles malformed JSON/responses", async () => {
    const scenarios: Array<{
      label: string;
      respond: () => Promise<unknown>;
      expectedCode: WidgetBridgeErrorCode;
      expectedRetryable: boolean;
      expectSubstring?: string;
    }> = [
      {
        label: "HTTP 403",
        respond: async () =>
          createMockFetchResponse({
            status: 403,
            body: { detail: "SECRET_INTERNAL_POLICY_DETAIL" },
          }),
        expectedCode: "FORBIDDEN",
        expectedRetryable: false,
      },
      {
        label: "HTTP 404",
        respond: async () => createMockFetchResponse({ status: 404 }),
        expectedCode: "UNAVAILABLE",
        expectedRetryable: false,
      },
      {
        label: "HTTP 429 with Retry-After",
        respond: async () =>
          createMockFetchResponse({ status: 429, headers: { "Retry-After": "12" } }),
        expectedCode: "RATE_LIMITED",
        expectedRetryable: true,
        expectSubstring: "12 seconds",
      },
      {
        label: "HTTP 422 invalid input",
        respond: async () => createMockFetchResponse({ status: 422 }),
        expectedCode: "INVALID_INPUT",
        expectedRetryable: false,
      },
      {
        label: "HTTP 503 unavailable",
        respond: async () =>
          createMockFetchResponse({ status: 503, headers: { "Retry-After": "5" } }),
        expectedCode: "UNAVAILABLE",
        expectedRetryable: true,
        expectSubstring: "5 seconds",
      },
      {
        label: "HTTP 500 internal error without leaking stack trace",
        respond: async () =>
          createMockFetchResponse({
            status: 500,
            body: { detail: "SQLAlchemy Traceback secret_db_password" },
          }),
        expectedCode: "INTERNAL_ERROR",
        expectedRetryable: true,
      },
      {
        label: "TimeoutError rejected",
        respond: async () => {
          const e = new Error("timed out");
          e.name = "TimeoutError";
          throw e;
        },
        expectedCode: "TIMEOUT",
        expectedRetryable: true,
      },
      {
        label: "Network drop",
        respond: async () => {
          throw new TypeError("socket hang up");
        },
        expectedCode: "NETWORK_ERROR",
        expectedRetryable: true,
      },
      {
        label: "Malformed JSON body",
        respond: async () =>
          createMockFetchResponse({ status: 200, rawTextJsonError: true }),
        expectedCode: "INTERNAL_ERROR",
        expectedRetryable: true,
      },
      {
        label: "Invalid reply schema (wrong role / missing conversation_id)",
        respond: async () =>
          createMockFetchResponse({
            status: 200,
            body: {
              conversation_id: "not-a-uuid",
              message: {
                id: "111e8400-e29b-41d4-a716-446655440000",
                role: "system",
                content: "Bad role",
                created_at: "2026-12-01T12:00:00Z",
              },
            },
          }),
        expectedCode: "INTERNAL_ERROR",
        expectedRetryable: true,
      },
    ];

    let activeRespond: () => Promise<unknown> = async () =>
      createMockFetchResponse({ status: 500 });

    const harness = createTransportHarness(async (call) => {
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        return createMockFetchResponse({
          status: 200,
          body: {
            token: "jwt.err.test",
            expires_at: new Date(1_700_000_000_000 + 600_000).toISOString(),
          },
        });
      }
      return activeRespond();
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);

    for (let i = 0; i < scenarios.length; i++) {
      const sc = scenarios[i];
      activeRespond = sc.respond;
      const cmid = `aaa00000-0000-4000-8000-00000000000${i}`;
      widget.sendAction(
        createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
          clientMessageId: cmid,
          message: `Test ${sc.label}`,
        })
      );
      await flushMicrotasks();

      const err = harness
        .getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR")
        .pop()!;
      assert.strictEqual(err.clientMessageId, cmid, sc.label);
      assert.strictEqual(err.code, sc.expectedCode, sc.label);
      assert.strictEqual(err.retryable, sc.expectedRetryable, sc.label);
      assert.ok(!err.message.includes("SECRET_INTERNAL"), sc.label);
      assert.ok(!err.message.includes("Traceback"), sc.label);
      assert.ok(!err.message.includes("jwt.err.test"), sc.label);
      if (sc.expectSubstring) {
        assert.ok(err.message.includes(sc.expectSubstring), sc.label);
      }
    }

    // Timeout via timer firing when fetch stays pending beyond CHAT_TIMEOUT_MS
    activeRespond = () => new Promise(() => {});
    const timeoutId = "bbb00000-0000-4000-8000-000000000001";
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: timeoutId,
        message: "Slow turn",
      })
    );
    await flushMicrotasks();
    harness.advanceTime(20_000);
    await flushMicrotasks();
    const timerErr = harness
      .getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR")
      .pop()!;
    assert.strictEqual(timerErr.code, "TIMEOUT");
    assert.strictEqual(timerErr.clientMessageId, timeoutId);
    assert.strictEqual(timerErr.retryable, true);

    harness.clearTimers();
  });

  test("12. Widget disposal aborts pending session & chat requests cleanly without postMessage leakage", async () => {
    let seenAbort = false;
    let deferredResolve: ((res: unknown) => void) | null = null;

    const harness = createTransportHarness(async (call) => {
      if (call.signal) {
        call.signal.addEventListener("abort", () => {
          seenAbort = true;
        });
      }
      return new Promise((resolve) => {
        deferredResolve = resolve;
      });
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);

    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: "ccc00000-0000-4000-8000-000000000001",
        message: "Pending on dispose",
      })
    );
    await flushMicrotasks();

    const frameCountAtDispose = harness.postedToIframe.length;
    (widget.instance.dispose as () => void)();
    assert.strictEqual(seenAbort, true);

    // Late backend resolution after dispose emits zero postMessage frames and leaves no state
    deferredResolve!(
      createMockFetchResponse({
        status: 200,
        body: {
          token: "jwt.late.token",
          expires_at: new Date(1_700_000_000_000 + 600_000).toISOString(),
        },
      })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.postedToIframe.length, frameCountAtDispose);

    harness.clearTimers();
  });

  test("14. Route integration serves secure loader & iframe controller makes zero direct backend fetch calls", async () => {
    const res = await getWidgetLoaderRoute();
    const routeScript = await res.text();
    assert.ok(routeScript.includes("/api/v1/chat/widget/session"));
    assert.ok(routeScript.includes("/api/v1/chat/messages"));

    const originalFetch = globalThis.fetch;
    let directIframeFetchCount = 0;
    globalThis.fetch = (async () => {
      directIframeFetchCount++;
      throw new Error("Iframe must never perform direct backend fetch calls");
    }) as typeof fetch;

    try {
      const postedToParent: unknown[] = [];
      const listeners: Array<(e: MessageEvent) => void> = [];
      const fakeParent = {
        postMessage: (data: unknown) => {
          postedToParent.push(data);
        },
      };
      const fakeWin: BridgeWindowAdapter = {
        parent: fakeParent,
        addEventListener: (_t, fn) => listeners.push(fn),
        removeEventListener: (_t, fn) => {
          const idx = listeners.indexOf(fn);
          if (idx >= 0) listeners.splice(idx, 1);
        },
      };

      const ctrl = createIframeBridgeController({
        widgetId: WIDGET_ID_A,
        verifiedParentOrigin: PARENT_ORIGIN,
        chatEnabled: true,
        windowTarget: fakeWin,
      });
      const unmount = ctrl.mount();
      const challengeMsg = createBridgeEnvelope("AGENTDESK_CHALLENGE", {
        widgetId: WIDGET_ID_A,
        instanceId: "ddd00000-0000-4000-8000-000000000001",
        challenge: "AbCdEfGhIjKlMnOpQrStUvWxYz123456",
      });
      listeners[0]({ origin: PARENT_ORIGIN, source: fakeParent, data: challengeMsg } as unknown as MessageEvent);
      listeners[0]({
        origin: PARENT_ORIGIN,
        source: fakeParent,
        data: createBridgeEnvelope("AGENTDESK_INIT", {
          widgetId: WIDGET_ID_A,
          instanceId: "ddd00000-0000-4000-8000-000000000001",
          isOpen: true,
        }),
      } as unknown as MessageEvent);

      assert.strictEqual(
        ctrl.sendMessage("eee00000-0000-4000-8000-000000000001", "Hello iframe!"),
        true
      );
      assert.strictEqual(
        ctrl.retryRequest("eee00000-0000-4000-8000-000000000001"),
        true
      );
      assert.strictEqual(ctrl.clearConversation(), true);
      assert.strictEqual(directIframeFetchCount, 0);
      unmount();
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("15. Iframe reload after active conversation resets local conversation & pending requests, ignores late responses, and starts a fresh thread", async () => {
    const CONV_1 = "aaa11111-1111-4111-8111-111111111111";
    const CONV_2 = "bbb22222-2222-4222-8222-222222222222";
    const MSG_GEN1_OK = "ccc11111-1111-4111-8111-111111111111";
    const MSG_GEN1_INFLIGHT = "ccc11111-1111-4111-8111-111111111112";
    const MSG_GEN2_NEW = "ddd22222-2222-4222-8222-222222222221";

    let pendingGen1Resolve: ((res: unknown) => void) | null = null;
    let gen1PendingAborted = false;
    let turnNumber = 0;

    const harness = createTransportHarness(async (call) => {
      assert.notStrictEqual(call.method, "DELETE");
      if (call.url.endsWith("/api/v1/chat/widget/session")) {
        return createMockFetchResponse({
          status: 200,
          body: {
            token: "jwt.reload.session",
            expires_at: new Date(1_700_000_000_000 + 600_000).toISOString(),
          },
        });
      }
      if (call.url.endsWith("/api/v1/chat/messages")) {
        turnNumber++;
        if (turnNumber === 1) {
          return createMockFetchResponse({
            status: 200,
            body: {
              conversation_id: CONV_1,
              message: {
                id: "eee11111-1111-4111-8111-111111111111",
                role: "assistant",
                content: "First thread answer",
                created_at: "2026-12-01T12:00:00Z",
              },
            },
          });
        }
        if (turnNumber === 2) {
          if (call.signal) {
            call.signal.addEventListener("abort", () => {
              gen1PendingAborted = true;
            });
          }
          return new Promise((resolve) => {
            pendingGen1Resolve = resolve;
          });
        }
        return createMockFetchResponse({
          status: 200,
          body: {
            conversation_id: CONV_2,
            message: {
              id: "eee22222-2222-4222-8222-222222222222",
              role: "assistant",
              content: "Fresh thread after reload",
              created_at: "2026-12-01T12:01:00Z",
            },
          },
        });
      }
      throw new Error(`Unexpected URL ${call.url}`);
    });

    const scriptBody = buildWidgetLoaderScript({ apiBaseUrl: API_BASE_URL });
    const widget = harness.mountAndHandshake(scriptBody, WIDGET_ID_A);

    // 1. Complete turn 1 in generation 1 -> establishes active CONV_1
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_GEN1_OK,
        message: "Initial message",
      })
    );
    await flushMicrotasks();
    assert.strictEqual(
      harness.getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY").length,
      1
    );

    // 2. Start turn 2 (using CONV_1) and leave it pending when iframe reloads
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_GEN1_INFLIGHT,
        message: "Pending before reload",
      })
    );
    await flushMicrotasks();
    assert.strictEqual(
      harness.fetchCalls[harness.fetchCalls.length - 1].body?.conversation_id,
      CONV_1
    );

    // 3. Reload iframe -> triggers generation 2 challenge handshake, resets local conversation & aborts pending fetch
    widget.iframe.dispatchEvent({ type: "load" });
    assert.strictEqual(widget.instance.generation, 2);
    assert.strictEqual(gen1PendingAborted, true);

    // Complete generation 2 handshake
    const gen2Challenge = harness.postedToIframe[harness.postedToIframe.length - 1].data as {
      type: string;
      payload: { widgetId: string; instanceId: string; challenge: string };
    };
    assert.strictEqual(gen2Challenge.type, "AGENTDESK_CHALLENGE");
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_READY", {
        widgetId: gen2Challenge.payload.widgetId,
        instanceId: gen2Challenge.payload.instanceId,
        challenge: gen2Challenge.payload.challenge,
      })
    );
    await flushMicrotasks();

    // 4. Late resolution from generation 1 must be ignored (no postMessage reply, no CONV_1 resurrection)
    const countAfterGen2Init = harness.postedToIframe.length;
    pendingGen1Resolve!(
      createMockFetchResponse({
        status: 200,
        body: {
          conversation_id: CONV_1,
          message: {
            id: "eee11111-1111-4111-8111-111111111199",
            role: "assistant",
            content: "Stale generation 1 late reply",
            created_at: "2026-12-01T12:00:30Z",
          },
        },
      })
    );
    await flushMicrotasks();
    assert.strictEqual(harness.postedToIframe.length, countAfterGen2Init);

    // 5. Retrying an old generation-1 clientMessageId after reload is unavailable
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_RETRY_REQUEST", {
        clientMessageId: MSG_GEN1_OK,
      })
    );
    await flushMicrotasks();
    const retryErr = harness
      .getMessagesOfType<ParentChatErrorPayload>("AGENTDESK_CHAT_ERROR")
      .pop()!;
    assert.strictEqual(retryErr.code, "INVALID_INPUT");
    assert.strictEqual(retryErr.retryable, false);

    // 6. Sending a new message in generation 2 starts a fresh thread (conversation_id: null)
    widget.sendAction(
      createBridgeEnvelope("AGENTDESK_SEND_MESSAGE", {
        clientMessageId: MSG_GEN2_NEW,
        message: "Hello after reload",
      })
    );
    await flushMicrotasks();
    const gen2MsgCall = harness.fetchCalls[harness.fetchCalls.length - 1];
    assert.strictEqual(gen2MsgCall.url, `${API_BASE_URL}/api/v1/chat/messages`);
    assert.strictEqual(gen2MsgCall.body?.conversation_id, null);
    assert.strictEqual(gen2MsgCall.body?.request_id, MSG_GEN2_NEW);

    const finalReply = harness
      .getMessagesOfType<ParentChatReplyPayload>("AGENTDESK_CHAT_REPLY")
      .pop()!;
    assert.strictEqual(finalReply.clientMessageId, MSG_GEN2_NEW);
    assert.strictEqual(finalReply.conversationId, CONV_2);

    // Zero DELETE endpoints were called
    assert.strictEqual(
      harness.fetchCalls.some((c) => c.method === "DELETE"),
      false
    );

    harness.clearTimers();
  });
});
