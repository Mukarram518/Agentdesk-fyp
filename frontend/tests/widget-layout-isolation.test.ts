import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import WidgetLayout from "../app/(widget)/layout";
import {
  PublicWidgetEmbedShell,
  isValidWidgetUuid,
  sanitizeParentOriginHint,
} from "../components/widget/PublicWidgetEmbedShell";

const FRONTEND_ROOT = path.resolve(process.cwd());

describe("Phase 7B.1.2: Dashboard / Widget Route Group Isolation", () => {
  test("route tree preserves all dashboard URLs without duplicate non-grouped routes", () => {
    const expectedDashboardFiles = [
      "app/(dashboard)/layout.tsx",
      "app/(dashboard)/page.tsx",
      "app/(dashboard)/agents/page.tsx",
      "app/(dashboard)/knowledge/page.tsx",
      "app/(dashboard)/login/page.tsx",
      "app/(dashboard)/register/page.tsx",
    ];
    for (const relPath of expectedDashboardFiles) {
      assert.ok(
        fs.existsSync(path.join(FRONTEND_ROOT, relPath)),
        `Expected dashboard route file missing: ${relPath}`
      );
    }

    const expectedWidgetFiles = [
      "app/(widget)/layout.tsx",
      "app/(widget)/widget/embed/page.tsx",
    ];
    for (const relPath of expectedWidgetFiles) {
      assert.ok(
        fs.existsSync(path.join(FRONTEND_ROOT, relPath)),
        `Expected widget route file missing: ${relPath}`
      );
    }

    // Ensure no legacy competing routes remain directly under app/
    const legacyPaths = [
      "app/page.tsx",
      "app/agents",
      "app/knowledge",
      "app/login",
      "app/register",
    ];
    for (const relPath of legacyPaths) {
      assert.ok(
        !fs.existsSync(path.join(FRONTEND_ROOT, relPath)),
        `Legacy duplicate route should not exist: ${relPath}`
      );
    }
  });

  test("root layout excludes AuthProvider/BusinessProvider and uses transparent body", () => {
    const rootLayoutSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app/layout.tsx"),
      "utf8"
    );
    const globalsCss = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app/globals.css"),
      "utf8"
    );

    assert.ok(!rootLayoutSource.includes("AuthProvider"));
    assert.ok(!rootLayoutSource.includes("BusinessProvider"));
    assert.ok(rootLayoutSource.includes("bg-transparent"));
    assert.ok(!rootLayoutSource.includes("bg-warm-ivory"));
    assert.ok(globalsCss.includes("background-color: transparent"));
  });

  test("dashboard layout preserves AuthProvider, BusinessProvider, and bg-warm-ivory background", async () => {
    const dashboardLayoutSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app/(dashboard)/layout.tsx"),
      "utf8"
    );
    assert.ok(dashboardLayoutSource.includes("AuthProvider"));
    assert.ok(dashboardLayoutSource.includes("BusinessProvider"));
    assert.ok(dashboardLayoutSource.includes("bg-warm-ivory"));

    const originalFetch = globalThis.fetch;
    try {
      // AuthProvider checks /me inside useEffect (not during SSR), render check verifies wrapper & styling
      globalThis.fetch = (() => {
        throw new Error("Unexpected fetch during SSR");
      }) as typeof fetch;

      const { default: DashboardLayout } = await import("../app/(dashboard)/layout");
      const html = renderToStaticMarkup(
        React.createElement(
          DashboardLayout,
          null,
          React.createElement("div", null, "Dashboard Child Content")
        )
      );

      assert.ok(html.includes('data-testid="dashboard-layout"'));
      assert.ok(html.includes("bg-warm-ivory"));
      assert.ok(html.includes("Dashboard Child Content"));
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("widget layout and embed shell are isolated from AuthProvider, BusinessProvider, AppShell, and /auth/me", () => {
    const widgetLayoutSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app/(widget)/layout.tsx"),
      "utf8"
    );
    const widgetPageSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "app/(widget)/widget/embed/page.tsx"),
      "utf8"
    );

    const widgetShellSource = fs.readFileSync(
      path.join(FRONTEND_ROOT, "components/widget/PublicWidgetEmbedShell.tsx"),
      "utf8"
    );

    for (const forbidden of [
      "AuthProvider",
      "BusinessProvider",
      "useAuth",
      "useBusiness",
      "AppShell",
      "Sidebar",
      "@/lib/auth",
      "@/lib/business",
      "@/components/layout",
    ]) {
      assert.ok(!widgetLayoutSource.includes(forbidden), `Widget layout referenced ${forbidden}`);
      assert.ok(!widgetPageSource.includes(forbidden), `Widget page referenced ${forbidden}`);
      assert.ok(!widgetShellSource.includes(forbidden), `Widget embed shell referenced ${forbidden}`);
    }

    const fetchCalls: string[] = [];
    const originalFetch = globalThis.fetch;
    try {
      globalThis.fetch = ((input: RequestInfo | URL) => {
        fetchCalls.push(String(input));
        throw new Error(`Forbidden network call during widget render: ${String(input)}`);
      }) as typeof fetch;

      const validId = "550e8400-e29b-41d4-a716-446655440000";
      const html = renderToStaticMarkup(
        React.createElement(
          WidgetLayout,
          null,
          React.createElement(PublicWidgetEmbedShell, {
            widgetId: validId,
            verifiedParentOrigin: "https://merchant.example",
            businessName: "Chat Assistant Loading",
            chatEnabled: true,
          })
        )
      );

      assert.strictEqual(fetchCalls.length, 0);
      assert.ok(html.includes('data-testid="widget-layout"'));
      assert.ok(html.includes("bg-transparent"));
      assert.ok(!html.includes("bg-warm-ivory"));
      assert.ok(html.includes('data-testid="widget-embed-shell"'));
      assert.ok(html.includes('data-verified-origin="true"'));
      assert.ok(html.includes("Chat Assistant Loading"));
      assert.ok(!html.includes("Dashboard"));
      assert.ok(!html.includes("Workspace Settings"));
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("invalid or missing widgetId and unsafe parentOrigin hints fail cleanly", () => {
    assert.strictEqual(isValidWidgetUuid("550e8400-e29b-41d4-a716-446655440000"), true);
    assert.strictEqual(isValidWidgetUuid("not-a-uuid"), false);
    assert.strictEqual(isValidWidgetUuid(""), false);
    assert.strictEqual(isValidWidgetUuid(undefined), false);

    assert.strictEqual(sanitizeParentOriginHint("HTTPS://Merchant.Example:8443/"), "https://merchant.example:8443");
    assert.strictEqual(sanitizeParentOriginHint("*"), null);
    assert.strictEqual(sanitizeParentOriginHint("null"), null);
    assert.strictEqual(sanitizeParentOriginHint("javascript:alert(1)"), null);
    assert.strictEqual(sanitizeParentOriginHint("https://merchant.example/path"), null);
    assert.strictEqual(sanitizeParentOriginHint(undefined), null);

    // Missing query parameters
    const missingHtml = renderToStaticMarkup(
      React.createElement(
        WidgetLayout,
        null,
        React.createElement(PublicWidgetEmbedShell, {})
      )
    );
    assert.ok(missingHtml.includes('data-testid="widget-embed-unavailable"'));
    assert.ok(missingHtml.includes("Chat Widget Unavailable"));
    assert.ok(missingHtml.includes("bg-transparent"));

    // Invalid UUID and unverified origin render unavailable state cleanly
    const invalidHtml = renderToStaticMarkup(
      React.createElement(
        WidgetLayout,
        null,
        React.createElement(PublicWidgetEmbedShell, {
          widgetId: "<script>alert(1)</script>",
          verifiedParentOrigin: "*",
        })
      )
    );
    assert.ok(invalidHtml.includes('data-testid="widget-embed-unavailable"'));
    assert.ok(!invalidHtml.includes("<script>alert(1)</script>"));

    // Valid UUID without verified parentOrigin fails closed to unavailable shell
    const validWithBadOriginHtml = renderToStaticMarkup(
      React.createElement(
        WidgetLayout,
        null,
        React.createElement(PublicWidgetEmbedShell, {
          widgetId: "550e8400-e29b-41d4-a716-446655440000",
          verifiedParentOrigin: null,
        })
      )
    );
    assert.ok(validWithBadOriginHtml.includes('data-testid="widget-embed-unavailable"'));
    assert.ok(validWithBadOriginHtml.includes('data-verified-origin="false"'));
  });
});
