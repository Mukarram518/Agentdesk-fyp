import test, { describe } from "node:test";
import assert from "node:assert/strict";
import React, { act, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient } from "../lib/api/client";
import { NotificationStore } from "../lib/notifications/notification-store";
import { NotificationBellDrawer } from "../components/notifications/NotificationBellDrawer";
import { NotificationPreferencesCard } from "../components/settings/NotificationPreferencesCard";
import type {
  NotificationItem,
  NotificationListResponse,
  NotificationPreferences,
} from "../types/notifications";

function makeNotification(overrides: Partial<NotificationItem> = {}): NotificationItem {
  return {
    id: "notif-1",
    business_id: "biz-1",
    event_type: "hot_lead",
    severity: "warning",
    title: "New Hot Lead Captured",
    message: "Ayesha showed high buying intent via web chat.",
    link_url: "/leads",
    resource_type: "lead",
    resource_id: "lead-1",
    is_read: false,
    read_at: null,
    created_at: new Date().toISOString(),
    ...overrides,
  };
}

function makePreferences(
  overrides: Partial<NotificationPreferences> = {}
): NotificationPreferences {
  return {
    business_id: "biz-1",
    in_app_enabled: true,
    email_enabled: true,
    sms_enabled: false,
    sms_phone_number: null,
    events: {
      hot_lead: true,
      booking_created: true,
      booking_cancelled: true,
      booking_rescheduled: true,
      integration_disconnected: true,
      knowledge_file_failed: true,
    },
    notification_email: null,
    notification_email_verified: false,
    suggested_login_email: "owner@clinic.pk",
    effective_email_recipient: "owner@clinic.pk",
    email_delivery_ready: true,
    google_calendar_account_email: null,
    sms_provider: "console",
    sms_delivery_ready: false,
    updated_at: new Date().toISOString(),
    ...overrides,
  };
}

describe("Phase 17 Stage 2 Frontend Notifications", () => {
  test("NotificationStore enforces tenantEpoch isolation, clears cache on switch/reset, and filters cross-tenant items", async () => {
    const slowFetch: { resolve?: (value: NotificationListResponse) => void } = {};

    const fakeClient = {
      listNotifications: () =>
        new Promise<NotificationListResponse>((resolve) => {
          slowFetch.resolve = resolve;
        }),
      getUnreadNotificationCount: async () => ({ unread_count: 3 }),
      markNotificationRead: async (id: string) =>
        makeNotification({ id, business_id: "biz-1", is_read: true }),
      markAllNotificationsRead: async () => ({ updated_count: 1, unread_count: 0 }),
    } as unknown as ApiClient;

    const store = new NotificationStore({ client: fakeClient, businessId: "biz-1" });
    const pendingPromise = store.fetchNotifications();

    // Switch tenant mid-flight -> epoch advances, stale response must be discarded
    store.setBusinessId("biz-2");
    assert.strictEqual(store.getTenantEpoch(), 1);
    assert.strictEqual(store.getSnapshot().items.length, 0);

    slowFetch.resolve?.({
      items: [makeNotification({ business_id: "biz-1" })],
      total: 1,
      unread_count: 1,
      limit: 20,
      offset: 0,
    });
    const staleResult = await pendingPromise;
    assert.strictEqual(staleResult, null);
    assert.strictEqual(store.getSnapshot().items.length, 0);

    // Defense-in-depth rejects mismatched business_id in same-epoch response
    const crossClient = {
      listNotifications: async () => ({
        items: [
          makeNotification({ id: "mine", business_id: "biz-1", is_read: false }),
          makeNotification({ id: "other", business_id: "biz-2", is_read: false }),
        ],
        total: 1,
        unread_count: 1,
        limit: 20,
        offset: 0,
      }),
      markNotificationRead: async (id: string) =>
        makeNotification({ id, business_id: "biz-1", is_read: true }),
      markAllNotificationsRead: async () => ({ updated_count: 1, unread_count: 0 }),
    } as unknown as ApiClient;

    const cleanStore = new NotificationStore({ client: crossClient, businessId: "biz-1" });
    await cleanStore.fetchNotifications();
    assert.deepStrictEqual(
      cleanStore.getSnapshot().items.map((i) => i.id),
      ["mine"]
    );
    assert.strictEqual(cleanStore.getSnapshot().unreadCount, 1);

    await cleanStore.markRead("mine");
    assert.strictEqual(cleanStore.getSnapshot().unreadCount, 0);

    cleanStore.reset();
    assert.strictEqual(cleanStore.getBusinessId(), null);
    assert.strictEqual(cleanStore.getSnapshot().items.length, 0);
  });

  test("ApiClient notification methods issue expected tenant-scoped requests", async () => {
    const calls: Array<{ url: string; method: string; body?: string }> = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      const body = typeof init?.body === "string" ? init.body : undefined;
      calls.push({ url, method, body });

      if (url.includes("/unread-count")) {
        return new Response(JSON.stringify({ unread_count: 2 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/read-all")) {
        return new Response(JSON.stringify({ updated_count: 2, unread_count: 0 }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/preferences")) {
        return new Response(JSON.stringify(makePreferences({ sms_enabled: true, sms_phone_number: "+923001234567" })), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/read")) {
        return new Response(JSON.stringify(makeNotification({ is_read: true })), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          items: [makeNotification()],
          total: 1,
          unread_count: 1,
          limit: 20,
          offset: 0,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    try {
      const client = new ApiClient("http://localhost:8000");
      await client.listNotifications({ unread_only: true, limit: 10, offset: 0 });
      await client.getUnreadNotificationCount();
      await client.markNotificationRead("notif-1");
      await client.markAllNotificationsRead();
      await client.getNotificationPreferences();
      await client.updateNotificationPreferences({
        sms_enabled: true,
        sms_phone_number: "+923001234567",
      });

      assert.strictEqual(calls.length, 6);
      assert.ok(calls[0].url.includes("/api/v1/notifications?unread_only=true&limit=10&offset=0"));
      assert.strictEqual(calls[2].method, "POST");
      assert.ok(calls[2].url.endsWith("/api/v1/notifications/notif-1/read"));
      assert.strictEqual(calls[3].method, "POST");
      assert.ok(calls[3].url.endsWith("/api/v1/notifications/read-all"));
      assert.strictEqual(calls[5].method, "PATCH");
      assert.ok(calls[5].body?.includes("+923001234567"));
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  test("NotificationBellDrawer and NotificationPreferencesCard render owner-friendly UI without exposing secrets", async () => {
    const store = new NotificationStore({ businessId: "biz-1" });
    const client = {
      listNotifications: async () => ({
        items: [makeNotification()],
        total: 1,
        unread_count: 4,
        limit: 20,
        offset: 0,
      }),
      getUnreadNotificationCount: async () => ({ unread_count: 4 }),
    } as unknown as ApiClient;

    // Pre-populate store to verify unread badge rendering cleanly
    const preStore = new NotificationStore({ client, businessId: "biz-1" });
    await preStore.fetchNotifications();
    preStore.getServerSnapshot = preStore.getSnapshot;

    const bellHtml = renderToStaticMarkup(
      React.createElement(NotificationBellDrawer, {
        businessId: "biz-1",
        isOwner: true,
        store: preStore,
        autoPollUnread: false,
      })
    );
    assert.ok(bellHtml.includes('id="notifications-btn"'));
    assert.ok(bellHtml.includes(">4<"));

    // 99+ cap check
    const highClient = {
      listNotifications: async () => ({
        items: [],
        total: 0,
        unread_count: 142,
        limit: 20,
        offset: 0,
      }),
    } as unknown as ApiClient;
    const highStore = new NotificationStore({ client: highClient, businessId: "biz-1" });
    await highStore.fetchNotifications();
    highStore.getServerSnapshot = highStore.getSnapshot;
    const highBellHtml = renderToStaticMarkup(
      React.createElement(NotificationBellDrawer, {
        businessId: "biz-1",
        isOwner: true,
        store: highStore,
        autoPollUnread: false,
      })
    );
    assert.ok(highBellHtml.includes("99+"));

    const prefsHtml = renderToStaticMarkup(
      React.createElement(NotificationPreferencesCard, {
        businessId: "biz-1",
        autoFetch: false,
        initialPreferences: makePreferences(),
      })
    );
    assert.ok(prefsHtml.includes("Alert Channels &amp; Event Preferences"));
    assert.ok(prefsHtml.includes("Hot lead captured"));
    assert.ok(prefsHtml.includes("Appointment booked"));
    assert.ok(prefsHtml.includes("Appointment cancelled"));
    assert.ok(prefsHtml.includes("Appointment rescheduled"));
    assert.ok(prefsHtml.includes("Integration disconnected"));
    assert.ok(prefsHtml.includes("Knowledge upload failed"));
    assert.ok(prefsHtml.includes("+923XXXXXXXXX"));
    assert.ok(!prefsHtml.toLowerCase().includes("twilio_auth_token"));
    assert.ok(!prefsHtml.toLowerCase().includes("twilio_account_sid"));

    // Clean unused variable warning guard
    assert.strictEqual(store.getSnapshot().unreadCount, 0);
  });

  test("NotificationStore prevents duplicate subscriptions, skips no-op emits, and cleans up listeners", () => {
    const store = new NotificationStore({ businessId: "biz-1" });
    let notifyCount = 0;
    const listener = () => {
      notifyCount += 1;
    };

    const unsubA = store.subscribe(listener);
    const unsubB = store.subscribe(listener);
    assert.strictEqual(store.getListenerCount(), 1);

    // Identical state transition/no-op business switch should not emit
    store.setBusinessId("biz-1");
    assert.strictEqual(notifyCount, 0);

    // Reset clears businessId, advances epoch, and notifies active listeners once
    store.reset();
    assert.strictEqual(notifyCount, 1);

    unsubA();
    assert.strictEqual(store.getListenerCount(), 0);
    unsubB();
    assert.strictEqual(store.getListenerCount(), 0);
  });

  test("Opening NotificationBellDrawer under StrictMode fetches safely outside render and cleans up on unmount", async () => {
    interface MiniNode {
      nodeType: number;
      tagName?: string;
      id: string;
      nodeValue?: string;
      textContent: string;
      parentNode: MiniNode | null;
      childNodes: MiniNode[];
      ownerDocument: MiniDoc;
      attributes: Record<string, string>;
      style: Record<string, string>;
      listeners: Map<string, Set<(ev: Record<string, unknown>) => void>>;
      appendChild: (child: MiniNode) => MiniNode;
      insertBefore: (child: MiniNode, ref: MiniNode | null) => MiniNode;
      removeChild: (child: MiniNode) => MiniNode;
      setAttribute: (k: string, v: string) => void;
      removeAttribute: (k: string) => void;
      getAttribute: (k: string) => string | undefined;
      addEventListener: (type: string, fn: (ev: Record<string, unknown>) => void) => void;
      removeEventListener: (type: string, fn: (ev: Record<string, unknown>) => void) => void;
      dispatchEvent: (ev: Record<string, unknown>) => boolean;
      contains: (other: MiniNode | null) => boolean;
      focus: () => void;
      blur: () => void;
      get firstChild(): MiniNode | null;
      get lastChild(): MiniNode | null;
      get nextSibling(): MiniNode | null;
      get previousSibling(): MiniNode | null;
      [key: string]: unknown;
    }

    interface MiniDoc {
      nodeType: number;
      defaultView: unknown;
      documentElement: MiniNode;
      body: MiniNode;
      activeElement: MiniNode | null;
      listeners: Map<string, Set<(ev: Record<string, unknown>) => void>>;
      createElement: (tag: string) => MiniNode;
      createElementNS: (_ns: string, tag: string) => MiniNode;
      createTextNode: (text: string) => MiniNode;
      createComment: (text: string) => MiniNode;
      addEventListener: (type: string, fn: (ev: Record<string, unknown>) => void) => void;
      removeEventListener: (type: string, fn: (ev: Record<string, unknown>) => void) => void;
    }

    const docRef: { current?: MiniDoc } = {};
    const makeNode = (nodeType: number, tagName?: string, text = ""): MiniNode => {
      const node: MiniNode = {
        nodeType,
        tagName: tagName?.toUpperCase(),
        id: "",
        nodeValue: nodeType === 3 || nodeType === 8 ? text : undefined,
        textContent: text,
        parentNode: null,
        childNodes: [],
        ownerDocument: docRef.current as MiniDoc,
        attributes: {},
        style: {},
        listeners: new Map(),
        appendChild(child: MiniNode) {
          if (child.parentNode) child.parentNode.removeChild(child);
          child.parentNode = node;
          node.childNodes.push(child);
          return child;
        },
        insertBefore(child: MiniNode, ref: MiniNode | null) {
          if (child.parentNode) child.parentNode.removeChild(child);
          child.parentNode = node;
          const idx = ref ? node.childNodes.indexOf(ref) : -1;
          if (idx >= 0) node.childNodes.splice(idx, 0, child);
          else node.childNodes.push(child);
          return child;
        },
        removeChild(child: MiniNode) {
          const idx = node.childNodes.indexOf(child);
          if (idx >= 0) node.childNodes.splice(idx, 1);
          child.parentNode = null;
          return child;
        },
        setAttribute(k: string, v: string) {
          node.attributes[k] = String(v);
          if (k === "id") node.id = String(v);
        },
        removeAttribute(k: string) {
          delete node.attributes[k];
          if (k === "id") node.id = "";
        },
        getAttribute(k: string) {
          return node.attributes[k];
        },
        addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
          let set = node.listeners.get(type);
          if (!set) {
            set = new Set();
            node.listeners.set(type, set);
          }
          set.add(fn);
        },
        removeEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
          node.listeners.get(type)?.delete(fn);
        },
        dispatchEvent(ev: Record<string, unknown>) {
          const type = String(ev.type || "");
          const payload = { ...ev, target: node, currentTarget: node, preventDefault() {}, stopPropagation() {} };
          for (const fn of Array.from(node.listeners.get(type) ?? [])) {
            fn(payload);
          }
          return true;
        },
        contains(other: MiniNode | null) {
          let cur = other;
          while (cur) {
            if (cur === node) return true;
            cur = cur.parentNode;
          }
          return false;
        },
        focus() {},
        blur() {},
        get firstChild() {
          return node.childNodes[0] ?? null;
        },
        get lastChild() {
          return node.childNodes[node.childNodes.length - 1] ?? null;
        },
        get nextSibling() {
          if (!node.parentNode) return null;
          const idx = node.parentNode.childNodes.indexOf(node);
          return idx >= 0 ? node.parentNode.childNodes[idx + 1] ?? null : null;
        },
        get previousSibling() {
          if (!node.parentNode) return null;
          const idx = node.parentNode.childNodes.indexOf(node);
          return idx > 0 ? node.parentNode.childNodes[idx - 1] ?? null : null;
        },
      };
      return node;
    };

    const doc: MiniDoc = {
      nodeType: 9,
      defaultView: null,
      documentElement: null as unknown as MiniNode,
      body: null as unknown as MiniNode,
      activeElement: null,
      listeners: new Map(),
      createElement: (tag: string) => makeNode(1, tag),
      createElementNS: (_ns: string, tag: string) => makeNode(1, tag),
      createTextNode: (txt: string) => makeNode(3, undefined, txt),
      createComment: (txt: string) => makeNode(8, undefined, txt),
      addEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
        let set = doc.listeners.get(type);
        if (!set) {
          set = new Set();
          doc.listeners.set(type, set);
        }
        set.add(fn);
      },
      removeEventListener(type: string, fn: (ev: Record<string, unknown>) => void) {
        doc.listeners.get(type)?.delete(fn);
      },
    };
    docRef.current = doc;
    doc.documentElement = makeNode(1, "html");
    doc.body = makeNode(1, "body");
    doc.documentElement.appendChild(doc.body);

    const findById = (rootNode: MiniNode, id: string): MiniNode | null => {
      if (rootNode.id === id) return rootNode;
      for (const child of rootNode.childNodes) {
        const hit = findById(child, id);
        if (hit) return hit;
      }
      return null;
    };

    const g = globalThis as unknown as Record<string, unknown>;
    const prevWindow = g.window;
    const prevSelf = g.self;
    const prevDocument = g.document;
    const prevElement = g.Element;
    const prevNode = g.Node;
    const prevActEnv = g.IS_REACT_ACT_ENVIRONMENT;
    const origError = console.error;
    const origWarn = console.warn;
    const consoleDiagnostics: string[] = [];

    const winObj = {
      document: doc,
      addEventListener: doc.addEventListener,
      removeEventListener: doc.removeEventListener,
      HTMLIFrameElement: function HTMLIFrameElement() {},
      HTMLElement: function HTMLElement() {},
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    };
    doc.defaultView = winObj;

    g.window = winObj;
    g.self = winObj;
    g.document = doc;
    g.Element = function Element() {};
    g.Node = function Node() {};
    g.IS_REACT_ACT_ENVIRONMENT = true;
    console.error = (...args: unknown[]) => {
      consoleDiagnostics.push(args.map((a) => String(a)).join(" "));
    };
    console.warn = (...args: unknown[]) => {
      consoleDiagnostics.push(args.map((a) => String(a)).join(" "));
    };

    let listCalls = 0;
    let unreadCalls = 0;
    const deferredList: { resolve?: (res: NotificationListResponse) => void } = {};
    const liveClient = {
      getUnreadNotificationCount: async () => {
        unreadCalls += 1;
        return { unread_count: 2 };
      },
      listNotifications: () => {
        listCalls += 1;
        return new Promise<NotificationListResponse>((resolve) => {
          deferredList.resolve = resolve;
        });
      },
      markNotificationRead: async (id: string) =>
        makeNotification({ id, business_id: "biz-1", is_read: true }),
      markAllNotificationsRead: async () => ({ updated_count: 2, unread_count: 0 }),
    } as unknown as ApiClient;

    const liveStore = new NotificationStore({ client: liveClient, businessId: "biz-1" });
    const container = doc.createElement("div");
    doc.body.appendChild(container);
    const root = createRoot(container as unknown as HTMLElement);

    try {
      await act(async () => {
        root.render(
          React.createElement(
            StrictMode,
            null,
            React.createElement(NotificationBellDrawer, {
              businessId: "biz-1",
              isOwner: true,
              store: liveStore,
              autoPollUnread: true,
            })
          )
        );
      });

      assert.strictEqual(listCalls, 0);
      assert.ok(unreadCalls >= 1);
      assert.strictEqual(liveStore.getListenerCount(), 1);

      const bellBtn = findById(container, "notifications-btn");
      assert.ok(bellBtn, "Expected notifications bell button");

      // Opening the drawer must NOT trigger setState-during-render warnings
      await act(async () => {
        const reactPropsKey = Object.keys(bellBtn).find((k) => k.startsWith("__reactProps$"));
        assert.ok(reactPropsKey, "Expected React event props on bell button");
        const onClick = (bellBtn[reactPropsKey] as { onClick?: () => void }).onClick;
        assert.ok(onClick);
        onClick();
      });

      assert.strictEqual(listCalls, 1);
      assert.strictEqual(liveStore.getSnapshot().isLoading, true);

      await act(async () => {
        deferredList.resolve?.({
          items: [makeNotification({ id: "n-live-1", business_id: "biz-1" })],
          total: 1,
          unread_count: 1,
          limit: 20,
          offset: 0,
        });
      });

      assert.strictEqual(liveStore.getSnapshot().isLoading, false);
      assert.strictEqual(liveStore.getSnapshot().items.length, 1);
      assert.strictEqual(liveStore.getListenerCount(), 1);

      // Verify zero React render-update or act warnings
      const renderWarnings = consoleDiagnostics.filter(
        (msg) =>
          msg.includes("Cannot update a component") ||
          msg.includes("while rendering a different component")
      );
      assert.deepStrictEqual(renderWarnings, []);

      // Trigger another fetch, unmount before resolution, and verify cleanup & zero post-unmount updates
      await act(async () => {
        const refetchPromise = liveStore.fetchNotifications();
        root.unmount();
        assert.strictEqual(liveStore.getListenerCount(), 0);
        deferredList.resolve?.({
          items: [makeNotification({ id: "n-live-2", business_id: "biz-1" })],
          total: 1,
          unread_count: 1,
          limit: 20,
          offset: 0,
        });
        await refetchPromise;
      });

      assert.strictEqual(liveStore.getListenerCount(), 0);
      assert.strictEqual(consoleDiagnostics.length, 0, `Unexpected console output: ${consoleDiagnostics.join(" | ")}`);
    } finally {
      console.error = origError;
      console.warn = origWarn;
      if (prevWindow === undefined) delete g.window;
      else g.window = prevWindow;
      if (prevSelf === undefined) delete g.self;
      else g.self = prevSelf;
      if (prevDocument === undefined) delete g.document;
      else g.document = prevDocument;
      if (prevElement === undefined) delete g.Element;
      else g.Element = prevElement;
      if (prevNode === undefined) delete g.Node;
      else g.Node = prevNode;
      if (prevActEnv === undefined) delete g.IS_REACT_ACT_ENVIRONMENT;
      else g.IS_REACT_ACT_ENVIRONMENT = prevActEnv;
    }
  });
});
