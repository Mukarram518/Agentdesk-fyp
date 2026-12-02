import test, { describe } from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

import { GET as getWidgetLoaderRoute } from "../app/(widget)/widget-loader.js/route";
import { WIDGET_LOADER_CACHE_CONTROL } from "../lib/widget/loader-script";

const WIDGET_ID_A = "550e8400-e29b-41d4-a716-446655440000";
const WIDGET_ID_B = "660e8400-e29b-41d4-a716-446655440111";

interface MockEvent {
  type: string;
  key?: string;
}

class MockNode {
  tagName: string;
  namespaceURI: string | null;
  parentNode: MockNode | null = null;
  children: MockNode[] = [];
  attributes = new Map<string, string>();
  listeners = new Map<string, Array<(event: MockEvent) => void>>();
  shadowRoot: MockShadowRoot | null = null;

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

  // Enforce no innerHTML usage dynamically at runtime
  set innerHTML(_val: string) {
    throw new Error("Unsafe innerHTML assignment detected in widget loader");
  }

  appendChild<T extends MockNode>(child: T): T {
    child.parentNode = this;
    this.children.push(child);
    return child;
  }

  setAttribute(name: string, value: string): void {
    const strVal = String(value);
    this.attributes.set(name, strVal);
    if (name === "id") this.id = strVal;
    if (name === "class") this.className = strVal;
    if (name === "src") this.src = strVal;
    if (name === "title") this.title = strVal;
    if (name === "referrerpolicy") this.referrerPolicy = strVal;
  }

  getAttribute(name: string): string | null {
    if (name === "id" && this.id) return this.id;
    if (name === "class" && this.className) return this.className;
    if (name === "src" && this.src) return this.src;
    if (name === "title" && this.title) return this.title;
    return this.attributes.get(name) ?? null;
  }

  addEventListener(type: string, listener: (event: MockEvent) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  dispatchEvent(event: MockEvent): void {
    const list = this.listeners.get(event.type) ?? [];
    for (const listener of [...list]) {
      listener(event);
    }
  }

  findAll(predicate: (node: MockNode) => boolean): MockNode[] {
    const matches: MockNode[] = [];
    for (const child of this.children) {
      if (predicate(child)) {
        matches.push(child);
      }
      matches.push(...child.findAll(predicate));
    }
    return matches;
  }

  findByClass(cls: string): MockNode | undefined {
    return this.findAll((node) =>
      node.className.split(/\s+/).includes(cls)
    )[0];
  }

  findByTag(tag: string): MockNode | undefined {
    const lower = tag.toLowerCase();
    return this.findAll((node) => node.tagName === lower)[0];
  }
}

class MockShadowRoot extends MockNode {
  readonly mode: string;
  readonly host: MockElement;

  constructor(host: MockElement, mode: string) {
    super("#shadow-root");
    this.host = host;
    this.mode = mode;
  }
}

class MockElement extends MockNode {
  private readonly onFocus: (el: MockElement) => void;

  constructor(
    tagName: string,
    onFocus: (el: MockElement) => void,
    namespaceURI: string | null = null
  ) {
    super(tagName, namespaceURI);
    this.onFocus = onFocus;
  }

  attachShadow(options: { mode: string }): MockShadowRoot {
    if (this.shadowRoot) {
      throw new Error("Shadow root already attached");
    }
    const shadow = new MockShadowRoot(this, options.mode);
    this.shadowRoot = shadow;
    return shadow;
  }

  focus(): void {
    this.onFocus(this);
  }
}

interface MockBrowserHarness {
  window: Record<string, unknown>;
  document: {
    readyState: string;
    body: MockElement | null;
    documentElement: MockElement;
    currentScript: MockElement | null;
    activeElement: MockElement | null;
    createElement: (tag: string) => MockElement;
    createElementNS: (ns: string, tag: string) => MockElement;
    addEventListener: (
      type: string,
      fn: (event: MockEvent) => void,
      opts?: { once?: boolean }
    ) => void;
    dispatchEvent: (event: MockEvent) => void;
  };
  createScriptTag: (attrs: Record<string, string>) => MockElement;
  runLoaderScript: (scriptBody: string, scriptTag: MockElement | null) => void;
  cleanupTimers: () => void;
  triggerNextTimeout: () => void;
}

function createMockBrowserHarness(options: {
  pageOrigin?: string;
  pageHref?: string;
  readyState?: string;
  hasBody?: boolean;
} = {}): MockBrowserHarness {
  const pageOrigin = options.pageOrigin ?? "https://storefront.example.com";
  const pageHref = options.pageHref ?? `${pageOrigin}/products/shoes`;
  const docListeners = new Map<
    string,
    Array<{ fn: (event: MockEvent) => void; once: boolean }>
  >();

  let activeElement: MockElement | null = null;
  const setFocus = (el: MockElement) => {
    activeElement = el;
  };

  const documentElement = new MockElement("html", setFocus);
  const body = options.hasBody === false ? null : new MockElement("body", setFocus);
  if (body) {
    documentElement.appendChild(body);
  }

  const documentObj: MockBrowserHarness["document"] = {
    readyState: options.readyState ?? "complete",
    body,
    documentElement,
    currentScript: null,
    get activeElement() {
      return activeElement;
    },
    createElement: (tag: string) => new MockElement(tag, setFocus),
    createElementNS: (ns: string, tag: string) => new MockElement(tag, setFocus, ns),
    addEventListener: (type, fn, opts) => {
      const list = docListeners.get(type) ?? [];
      list.push({ fn, once: Boolean(opts?.once) });
      docListeners.set(type, list);
    },
    dispatchEvent: (event: MockEvent) => {
      const list = docListeners.get(event.type) ?? [];
      const remaining: typeof list = [];
      for (const entry of list) {
        entry.fn(event);
        if (!entry.once) {
          remaining.push(entry);
        }
      }
      docListeners.set(event.type, remaining);
    },
  };

  const windowObj: Record<string, unknown> = {
    location: {
      origin: pageOrigin,
      href: pageHref,
    },
    existingAppState: "preserved",
  };

  let nextTimerId = 1;
  const pendingTimers = new Map<number, () => void>();

  const contextGlobals = {
    window: windowObj,
    document: documentObj,
    URL,
    Map,
    Set,
    Symbol,
    Object,
    String,
    Boolean,
    setTimeout: (fn: () => void) => {
      const id = nextTimerId++;
      pendingTimers.set(id, fn);
      return id;
    },
    clearTimeout: (id: number) => {
      pendingTimers.delete(id);
    },
  };
  const vmContext = vm.createContext(contextGlobals);

  return {
    window: windowObj,
    document: documentObj,
    createScriptTag(attrs: Record<string, string>) {
      const el = new MockElement("script", setFocus);
      for (const [k, v] of Object.entries(attrs)) {
        el.setAttribute(k, v);
      }
      return el;
    },
    runLoaderScript(scriptBody: string, scriptTag: MockElement | null) {
      documentObj.currentScript = scriptTag;
      try {
        vm.runInContext(scriptBody, vmContext);
      } finally {
        documentObj.currentScript = null;
      }
    },
    cleanupTimers() {
      pendingTimers.clear();
    },
    triggerNextTimeout() {
      const first = pendingTimers.entries().next();
      if (!first.done) {
        const [id, fn] = first.value;
        pendingTimers.delete(id);
        fn();
      }
    },
  };
}

describe("Phase 7B.2: Public JavaScript Embed Loader", () => {
  test("Route endpoint serves vanilla JS IIFE with strict headers and no secrets or React", async () => {
    const res = await getWidgetLoaderRoute();
    assert.strictEqual(res.status, 200);
    assert.strictEqual(
      res.headers.get("Content-Type"),
      "application/javascript; charset=utf-8"
    );
    assert.strictEqual(res.headers.get("X-Content-Type-Options"), "nosniff");
    assert.strictEqual(res.headers.get("Cache-Control"), WIDGET_LOADER_CACHE_CONTROL);

    const scriptBody = await res.text();
    assert.ok(scriptBody.startsWith("(function () {"));
    assert.ok(!scriptBody.includes("React"));
    assert.ok(!scriptBody.includes("INTERNAL_WIDGET_CONFIG_SECRET"));
    assert.ok(!scriptBody.includes("X-AgentDesk-Internal-"));
    assert.ok(!scriptBody.includes("agentdesk.com"));
    assert.ok(!scriptBody.includes("localStorage"));
    assert.ok(!scriptBody.includes("sessionStorage"));
    assert.ok(!scriptBody.includes("document.cookie"));
    assert.ok(scriptBody.includes("/api/v1/chat/widget/session"));
    assert.ok(scriptBody.includes("/api/v1/chat/messages"));
    assert.ok(scriptBody.includes('credentials: "omit"'));
  });

  test("Configuration (1-8): derives iframe origin from script.src, preserves customer parentOrigin, and ignores attribute overrides", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();

    const harness = createMockBrowserHarness({
      pageOrigin: "https://shop.customer-site.com",
      pageHref: "https://shop.customer-site.com/checkout?item=42",
    });

    const scriptTag = harness.createScriptTag({
      src: "https://widget-host.agentdesk.example:8443/widget-loader.js",
      "data-widget-id": WIDGET_ID_A.toUpperCase(),
      "data-iframe-origin": "https://evil-override.example",
      "data-api-url": "https://evil-api.example",
    });

    harness.runLoaderScript(scriptBody, scriptTag);

    assert.strictEqual(harness.document.body?.children.length, 1);
    const host = harness.document.body!.children[0];
    assert.strictEqual(host.getAttribute("data-agentdesk-widget-id"), WIDGET_ID_A);

    const iframe = host.shadowRoot?.findByTag("iframe");
    assert.ok(iframe);
    const parsedIframeUrl = new URL(iframe.src);
    assert.strictEqual(parsedIframeUrl.origin, "https://widget-host.agentdesk.example:8443");
    assert.strictEqual(parsedIframeUrl.pathname, "/widget/embed");
    assert.strictEqual(parsedIframeUrl.searchParams.get("widgetId"), WIDGET_ID_A);
    assert.strictEqual(
      parsedIframeUrl.searchParams.get("parentOrigin"),
      "https://shop.customer-site.com"
    );
    assert.ok(!iframe.src.includes("evil-override.example"));
    assert.ok(!iframe.src.includes("evil-api.example"));
  });

  test("Configuration (2-4, 28): missing/invalid widgetId or missing script src renders safe fallback without mounting an iframe", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();

    const invalidCases: Array<{
      name: string;
      attrs: Record<string, string> | null;
    }> = [
      {
        name: "missing widget ID",
        attrs: { src: "https://cdn.widget.example/widget-loader.js" },
      },
      {
        name: "invalid widget ID",
        attrs: {
          src: "https://cdn.widget.example/widget-loader.js",
          "data-widget-id": "not-a-uuid<script>",
        },
      },
      {
        name: "missing script src",
        attrs: { "data-widget-id": WIDGET_ID_A },
      },
      {
        name: "missing currentScript",
        attrs: null,
      },
    ];

    for (const tc of invalidCases) {
      const harness = createMockBrowserHarness();
      const scriptTag = tc.attrs ? harness.createScriptTag(tc.attrs) : null;
      harness.runLoaderScript(scriptBody, scriptTag);

      assert.strictEqual(
        harness.document.body?.children.length,
        1,
        `${tc.name} should mount single safe fallback container`
      );
      const host = harness.document.body!.children[0];
      const shadow = host.shadowRoot;
      assert.ok(shadow);
      assert.strictEqual(shadow.findByTag("iframe"), undefined);
      const shell = shadow.findByClass("adw-shell");
      assert.strictEqual(shell?.getAttribute("data-state"), "config-error");

      const statusTitle = shadow.findByClass("adw-status-title");
      assert.ok(statusTitle?.textContent.includes("Unavailable"));
      assert.ok(!statusTitle?.textContent.includes("http"));
    }
  });

  test("Duplicate protection (9-11, 30): prevents duplicate launchers for identical widgetId and isolates distinct widgetIds", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();
    const harness = createMockBrowserHarness();

    const tag1 = harness.createScriptTag({
      src: "https://widgets.example.com/widget-loader.js",
      "data-widget-id": WIDGET_ID_A,
    });
    harness.runLoaderScript(scriptBody, tag1);
    assert.strictEqual(harness.document.body?.children.length, 1);

    const originalLauncher = harness.document.body!.children[0].shadowRoot!.findByClass("adw-launcher")!;
    originalLauncher.dispatchEvent({ type: "click" });
    assert.strictEqual(originalLauncher.getAttribute("aria-expanded"), "true");

    // Duplicate script tag for the same widget ID must be a no-op and preserve existing open state
    const tag2Duplicate = harness.createScriptTag({
      src: "https://widgets.example.com/widget-loader.js",
      "data-widget-id": WIDGET_ID_A.toUpperCase(),
    });
    harness.runLoaderScript(scriptBody, tag2Duplicate);
    assert.strictEqual(harness.document.body?.children.length, 1);
    assert.strictEqual(originalLauncher.getAttribute("aria-expanded"), "true");
    assert.strictEqual(harness.window.existingAppState, "preserved");

    // Distinct widget ID creates a separate keyed entry in Map registry
    const tag3Distinct = harness.createScriptTag({
      src: "https://widgets.example.com/widget-loader.js",
      "data-widget-id": WIDGET_ID_B,
    });
    harness.runLoaderScript(scriptBody, tag3Distinct);
    assert.strictEqual(harness.document.body?.children.length, 2);
  });

  test("Synchronous config capture works even when mounted asynchronously on DOMContentLoaded", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();
    const harness = createMockBrowserHarness({ readyState: "loading" });

    const scriptTag = harness.createScriptTag({
      src: "https://app.widget.example/widget-loader.js",
      "data-widget-id": WIDGET_ID_A,
    });

    // currentScript is reset to null in finally block right after runLoaderScript returns
    harness.runLoaderScript(scriptBody, scriptTag);
    assert.strictEqual(harness.document.body?.children.length, 0);

    // Triggering DOMContentLoaded later still mounts using the synchronously captured config
    harness.document.readyState = "interactive";
    harness.document.dispatchEvent({ type: "DOMContentLoaded" });
    assert.strictEqual(harness.document.body?.children.length, 1);
    const iframe = harness.document.body!.children[0].shadowRoot!.findByTag("iframe");
    assert.ok(iframe);
    assert.strictEqual(
      new URL(iframe.src).origin,
      "https://app.widget.example"
    );
  });

  test("DOM, Shadow DOM, accessibility, Escape handling & iframe persistence (12-27)", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();
    const harness = createMockBrowserHarness({
      pageOrigin: "https://merchant.example",
    });

    const scriptTag = harness.createScriptTag({
      src: "https://agentdesk.example/widget-loader.js",
      "data-widget-id": WIDGET_ID_A,
    });
    harness.runLoaderScript(scriptBody, scriptTag);

    const host = harness.document.body!.children[0];
    const shadow = host.shadowRoot!;
    assert.strictEqual(shadow.mode, "open");

    // Style scoped inside Shadow DOM covering responsive, safe-area & reduced-motion rules
    const styleEl = shadow.findByTag("style");
    assert.ok(styleEl);
    assert.ok(styleEl.textContent.includes(":host{all:initial"));
    assert.ok(styleEl.textContent.includes("width:56px;height:56px"));
    assert.ok(styleEl.textContent.includes("width:380px"));
    assert.ok(styleEl.textContent.includes("height:600px"));
    assert.ok(styleEl.textContent.includes("100dvh"));
    assert.ok(styleEl.textContent.includes("100vh"));
    assert.ok(styleEl.textContent.includes("safe-area-inset-bottom"));
    assert.ok(styleEl.textContent.includes("safe-area-inset-top"));
    assert.ok(styleEl.textContent.includes("max-width:100vw"));
    assert.ok(styleEl.textContent.includes("prefers-reduced-motion:reduce"));

    // Launcher accessible semantics
    const launcher = shadow.findByClass("adw-launcher")!;
    const panel = shadow.findByClass("adw-panel")!;
    const closeBtn = shadow.findByClass("adw-close-btn")!;
    assert.strictEqual(launcher.getAttribute("aria-label"), "Open chat assistant");
    assert.strictEqual(launcher.getAttribute("aria-expanded"), "false");
    assert.strictEqual(launcher.getAttribute("aria-controls"), panel.id);
    assert.strictEqual(panel.getAttribute("role"), "dialog");
    assert.strictEqual(panel.getAttribute("aria-hidden"), "true");
    assert.strictEqual(panel.getAttribute("data-open"), "false");

    // Inline SVG icons built via createElementNS (never innerHTML)
    const svgs = shadow.findAll((node) => node.tagName === "svg");
    assert.ok(svgs.length >= 2);
    for (const svg of svgs) {
      assert.strictEqual(svg.namespaceURI, "http://www.w3.org/2000/svg");
    }

    // Iframe security attributes
    const initialIframe = shadow.findByTag("iframe")!;
    assert.strictEqual(initialIframe.referrerPolicy, "no-referrer");
    assert.strictEqual(
      initialIframe.getAttribute("sandbox"),
      "allow-scripts allow-same-origin"
    );
    assert.strictEqual(initialIframe.getAttribute("allow"), null);
    assert.ok(!initialIframe.src.includes("token"));
    assert.ok(!initialIframe.src.includes("secret"));

    // Open -> close -> reopen preserves the exact same iframe instance
    launcher.dispatchEvent({ type: "click" });
    assert.strictEqual(panel.getAttribute("data-open"), "true");
    assert.strictEqual(panel.getAttribute("aria-hidden"), "false");
    assert.strictEqual(launcher.getAttribute("aria-expanded"), "true");
    assert.strictEqual(launcher.getAttribute("aria-label"), "Close chat assistant");

    // Escape closes dialog and restores focus to launcher
    shadow.dispatchEvent({ type: "keydown", key: "Escape" });
    assert.strictEqual(panel.getAttribute("data-open"), "false");
    assert.strictEqual(panel.getAttribute("aria-hidden"), "true");
    assert.strictEqual(launcher.getAttribute("aria-expanded"), "false");
    assert.strictEqual(harness.document.activeElement, launcher);

    // Reopen via launcher and close via panel header close button
    launcher.dispatchEvent({ type: "click" });
    assert.strictEqual(panel.getAttribute("data-open"), "true");
    closeBtn.dispatchEvent({ type: "click" });
    assert.strictEqual(panel.getAttribute("data-open"), "false");
    assert.strictEqual(shadow.findByTag("iframe"), initialIframe);
  });

  test("Loading and iframe error states transition safely without claiming chat connectivity (29)", async () => {
    const res = await getWidgetLoaderRoute();
    const scriptBody = await res.text();
    const harness = createMockBrowserHarness();

    const scriptTag = harness.createScriptTag({
      src: "https://agentdesk.example/widget-loader.js",
      "data-widget-id": WIDGET_ID_A,
    });
    harness.runLoaderScript(scriptBody, scriptTag);

    const shadow = harness.document.body!.children[0].shadowRoot!;
    const shell = shadow.findByClass("adw-shell")!;
    const iframe = shadow.findByTag("iframe")!;
    const statusOverlay = shadow.findByClass("adw-status")!;
    const statusTitle = shadow.findByClass("adw-status-title")!;
    const launcher = shadow.findByClass("adw-launcher")!;
    const panel = shadow.findByClass("adw-panel")!;
    const fallbackBtn = shadow.findByClass("adw-fallback-btn")!;

    assert.strictEqual(shell.getAttribute("data-state"), "loading");
    assert.strictEqual(statusOverlay.hidden, false);

    // Successful iframe document load hides overlay without falsely claiming chat connection
    iframe.dispatchEvent({ type: "load" });
    assert.strictEqual(shell.getAttribute("data-state"), "loaded");
    assert.strictEqual(statusOverlay.hidden, true);
    assert.ok(!statusTitle.textContent.toLowerCase().includes("connected"));

    // Error event displays safe fallback UI and preserves close/reopen capability
    iframe.dispatchEvent({ type: "error" });
    assert.strictEqual(shell.getAttribute("data-state"), "error");
    assert.strictEqual(statusOverlay.hidden, false);
    assert.strictEqual(iframe.hidden, true);
    assert.strictEqual(fallbackBtn.hidden, false);
    assert.ok(statusTitle.textContent.includes("Unavailable"));

    launcher.dispatchEvent({ type: "click" });
    assert.strictEqual(panel.getAttribute("data-open"), "true");
    fallbackBtn.dispatchEvent({ type: "click" });
    assert.strictEqual(panel.getAttribute("data-open"), "false");
    assert.strictEqual(harness.document.activeElement, launcher);

    // Timeout fallback test on a second distinct widget
    const scriptTagB = harness.createScriptTag({
      src: "https://agentdesk.example/widget-loader.js",
      "data-widget-id": WIDGET_ID_B,
    });
    harness.runLoaderScript(scriptBody, scriptTagB);
    const shadowB = harness.document.body!.children[1].shadowRoot!;
    const shellB = shadowB.findByClass("adw-shell")!;
    assert.strictEqual(shellB.getAttribute("data-state"), "loading");
    harness.triggerNextTimeout();
    assert.strictEqual(shellB.getAttribute("data-state"), "error");
    assert.strictEqual(shadowB.findByTag("iframe")!.hidden, true);
  });
});
