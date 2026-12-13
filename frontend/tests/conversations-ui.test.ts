import test, { describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  navItems,
  resolveSidebarActiveItem,
  SidebarNav,
} from "../components/layout/Sidebar";
import {
  ConversationDetailView,
  ConversationFiltersBar,
  ConversationHistoryView,
  ConversationList,
  ConversationPagination,
} from "../components/conversations";
import { ApiClient } from "../lib/api/client";
import {
  buildConversationDetailQueryKey,
  buildConversationListQueryKey,
  ConversationStore,
} from "../lib/conversations/conversation-store";
import type {
  ConversationDetail,
  ConversationSummary,
} from "../types/conversations";

describe("Frontend Conversation History & Detail UI (Phase 13)", () => {
  test("Sidebar links Conversations to /conversations and marks detail sub-routes active", () => {
    const convNav = navItems.find((item) => item.id === "conversations");
    assert.ok(convNav);
    assert.strictEqual(convNav.href, "/conversations");
    assert.strictEqual(
      resolveSidebarActiveItem(undefined, "/conversations"),
      "conversations"
    );
    assert.strictEqual(
      resolveSidebarActiveItem(undefined, "/conversations/abc-123"),
      "conversations"
    );

    const html = renderToStaticMarkup(
      React.createElement(SidebarNav, { pathname: "/conversations/abc-123" })
    );
    assert.ok(html.includes('href="/conversations"'));
    assert.ok(html.includes('aria-current="page"'));
  });

  test("ConversationList and ConversationHistoryView render multi-channel cards, RTL previews, empty, and error states", () => {
    const items: ConversationSummary[] = [
      {
        id: "conv-wa",
        business_id: "biz-1",
        channel: "whatsapp",
        language: "ur",
        status: "completed",
        started_at: "2026-10-01T10:00:00Z",
        ended_at: "2026-10-01T10:05:00Z",
        outcome: "faq_answered",
        summary: null,
        external_contact_id: "923001234567",
        message_count: 4,
        last_message_preview: "گیارہویں کلاس کی کتاب دستیاب ہے۔",
        last_message_at: "2026-10-01T10:04:00Z",
        created_at: "2026-10-01T10:00:00Z",
        updated_at: "2026-10-01T10:05:00Z",
      },
      {
        id: "conv-voice",
        business_id: "biz-1",
        channel: "voice",
        language: "mixed",
        status: "completed",
        started_at: "2026-10-02T12:00:00Z",
        ended_at: "2026-10-02T12:03:00Z",
        outcome: "stopped_by_client",
        summary: "Asked about Saturday clinic hours.",
        external_contact_id: null,
        message_count: 5,
        last_message_preview: "Ji bilkul, Saturday ko open hain.",
        last_message_at: "2026-10-02T12:02:00Z",
        created_at: "2026-10-02T12:00:00Z",
        updated_at: "2026-10-02T12:03:00Z",
      },
    ];

    const listHtml = renderToStaticMarkup(
      React.createElement(ConversationList, { conversations: items })
    );
    assert.ok(listHtml.includes('href="/conversations/conv-wa"'));
    assert.ok(listHtml.includes('href="/conversations/conv-voice"'));
    assert.ok(listHtml.includes("WhatsApp"));
    assert.ok(listHtml.includes("Voice"));
    assert.ok(listHtml.includes("923001234567"));
    assert.ok(listHtml.includes('dir="rtl"'));
    assert.ok(listHtml.includes("4 messages"));

    // Empty state via store with 0 conversations
    const emptyStore = new ConversationStore({
      client: new ApiClient("http://127.0.0.1:8000"),
      businessId: "biz-1",
    });
    const emptyHtml = renderToStaticMarkup(
      React.createElement(ConversationHistoryView, {
        businessId: "biz-1",
        businessName: "Apex Books",
        store: emptyStore,
        autoFetch: false,
      })
    );
    assert.ok(emptyHtml.includes("Conversation History"));
    assert.ok(emptyHtml.includes("No conversations yet"));

    // Error state surfaced safely
    const listKey = buildConversationListQueryKey("biz-1", {});
    (
      emptyStore as unknown as {
        state: { listQueries: Record<string, unknown> };
        getServerSnapshot: typeof emptyStore.getSnapshot;
      }
    ).state = {
      ...emptyStore.getSnapshot(),
      listQueries: {
        [listKey]: {
          data: null,
          isLoading: false,
          error: "Unable to load conversation history.",
          isStale: true,
          updatedAt: Date.now(),
        },
      },
    };
    (
      emptyStore as unknown as {
        getServerSnapshot: typeof emptyStore.getSnapshot;
      }
    ).getServerSnapshot = emptyStore.getSnapshot;
    const errHtml = renderToStaticMarkup(
      React.createElement(ConversationHistoryView, {
        businessId: "biz-1",
        store: emptyStore,
        autoFetch: false,
      })
    );
    assert.ok(errHtml.includes("Unable to load conversation history."));
  });

  test("ConversationDetailView renders Back link, metadata, Urdu RTL + English LTR messages, and WhatsApp delivery badge", () => {
    const store = new ConversationStore({
      client: new ApiClient("http://127.0.0.1:8000"),
      businessId: "biz-1",
    });

    const detail: ConversationDetail = {
      id: "conv-detail-1",
      business_id: "biz-1",
      channel: "whatsapp",
      language: "ur",
      status: "completed",
      started_at: "2026-10-01T10:00:00Z",
      ended_at: "2026-10-01T10:08:00Z",
      outcome: "faq_answered",
      summary: "Customer confirmed price in Urdu.",
      external_contact_id: "923001234567",
      message_count: 2,
      messages: [
        {
          id: "m1",
          conversation_id: "conv-detail-1",
          business_id: "biz-1",
          role: "user",
          content: "مجھے گیارہویں کلاس کی کتاب چاہیے۔",
          reply_to_id: null,
          delivery_status: null,
          delivery_status_updated_at: null,
          created_at: "2026-10-01T10:01:00Z",
        },
        {
          id: "m2",
          conversation_id: "conv-detail-1",
          business_id: "biz-1",
          role: "assistant",
          content: "The 11th class book is available for 850 PKR.",
          reply_to_id: "m1",
          delivery_status: "delivered",
          delivery_status_updated_at: "2026-10-01T10:02:00Z",
          created_at: "2026-10-01T10:01:30Z",
        },
      ],
      created_at: "2026-10-01T10:00:00Z",
      updated_at: "2026-10-01T10:08:00Z",
    };

    const detailKey = buildConversationDetailQueryKey("biz-1", "conv-detail-1");
    (
      store as unknown as {
        state: { detailQueries: Record<string, unknown> };
      }
    ).state = {
      ...store.getSnapshot(),
      detailQueries: {
        [detailKey]: {
          data: detail,
          isLoading: false,
          error: null,
          isStale: false,
          updatedAt: Date.now(),
        },
      },
    };
    (
      store as unknown as { getServerSnapshot: typeof store.getSnapshot }
    ).getServerSnapshot = store.getSnapshot;

    const html = renderToStaticMarkup(
      React.createElement(ConversationDetailView, {
        businessId: "biz-1",
        conversationId: "conv-detail-1",
        store,
        autoFetch: false,
      })
    );
    assert.ok(html.includes('href="/conversations"'));
    assert.ok(html.includes("Back to Conversations"));
    assert.ok(html.includes("923001234567"));
    assert.ok(html.includes("Customer confirmed price in Urdu."));
    assert.ok(html.includes("Outcome: Faq answered"));
    assert.ok(html.includes("Delivered"));
    assert.ok(html.includes('dir="rtl"'));
    assert.ok(html.includes('dir="ltr"'));
    assert.ok(html.includes("مجھے گیارہویں کلاس کی کتاب چاہیے۔"));
    assert.ok(html.includes("The 11th class book is available for 850 PKR."));

    // Error state preserves Back to Conversations link
    const errStore = new ConversationStore({
      client: new ApiClient("http://127.0.0.1:8000"),
      businessId: "biz-1",
    });
    const missingKey = buildConversationDetailQueryKey("biz-1", "missing-conv");
    (
      errStore as unknown as {
        state: { detailQueries: Record<string, unknown> };
      }
    ).state = {
      ...errStore.getSnapshot(),
      detailQueries: {
        [missingKey]: {
          data: null,
          isLoading: false,
          error: "Conversation not found or no longer accessible.",
          isStale: true,
          updatedAt: Date.now(),
        },
      },
    };
    (
      errStore as unknown as {
        getServerSnapshot: typeof errStore.getSnapshot;
      }
    ).getServerSnapshot = errStore.getSnapshot;
    const errHtml = renderToStaticMarkup(
      React.createElement(ConversationDetailView, {
        businessId: "biz-1",
        conversationId: "missing-conv",
        store: errStore,
        autoFetch: false,
      })
    );
    assert.ok(errHtml.includes("Conversation not found or no longer accessible."));
    assert.ok(errHtml.includes("Back to Conversations"));
  });

  test("ConversationFiltersBar and ConversationPagination render controls and counts accurately", () => {
    const filterHtml = renderToStaticMarkup(
      React.createElement(ConversationFiltersBar, {
        filters: { channel: "voice", language: "ur", limit: 20, offset: 0 },
        isLoading: false,
        onApply: () => {},
        onReset: () => {},
      })
    );
    assert.ok(filterHtml.includes("Channel"));
    assert.ok(filterHtml.includes("Language"));
    assert.ok(filterHtml.includes("All languages"));
    assert.ok(filterHtml.includes('value="en"'));
    assert.ok(filterHtml.includes('value="ur"'));
    assert.ok(filterHtml.includes('value="mixed"'));
    assert.ok(filterHtml.includes("Roman Urdu / Mixed"));
    assert.ok(filterHtml.includes("Status"));
    assert.ok(filterHtml.includes("Date from"));
    assert.ok(filterHtml.includes("Date to"));
    assert.ok(filterHtml.includes("Apply Filters"));

    const pageHtml = renderToStaticMarkup(
      React.createElement(ConversationPagination, {
        total: 45,
        limit: 20,
        offset: 20,
        currentCount: 20,
        isLoading: false,
        onPageChange: () => {},
      })
    );
    assert.ok(pageHtml.includes("21"));
    assert.ok(pageHtml.includes("40"));
    assert.ok(pageHtml.includes("45"));
    assert.ok(pageHtml.includes("Page "));
  });

  test("Dashboard sidebar highlights Dashboard immediately on single-click navigation from other pages", () => {
    // 1. Dashboard route resolves to 'dashboard' even if activeItem still holds previous page ID
    for (const previousItem of [
      "leads",
      "conversations",
      "agents",
      "knowledge",
      "appointments",
      "voice",
      "settings",
    ]) {
      assert.strictEqual(resolveSidebarActiveItem(previousItem, "/"), "dashboard");
    }

    // 2. Navigating from Leads to '/' renders only Dashboard highlighted & active, Leads inactive
    const htmlOnDashboard = renderToStaticMarkup(
      React.createElement(SidebarNav, { pathname: "/", activeItem: "leads" })
    );
    const matches = htmlOnDashboard.match(/aria-current="page"/g) ?? [];
    assert.strictEqual(matches.length, 1);
    const dashboardAnchor = htmlOnDashboard.match(/<a [^>]*id="nav-dashboard"[^>]*>/)?.[0] ?? "";
    const leadsAnchor = htmlOnDashboard.match(/<a [^>]*id="nav-leads"[^>]*>/)?.[0] ?? "";
    assert.ok(dashboardAnchor.includes('href="/"'));
    assert.ok(dashboardAnchor.includes('aria-current="page"'));
    assert.ok(dashboardAnchor.includes("bg-cherry-light text-cherry"));
    assert.ok(leadsAnchor.includes('href="/leads"'));
    assert.ok(!leadsAnchor.includes('aria-current="page"'));
    assert.ok(!leadsAnchor.includes("bg-cherry-light text-cherry"));

    // 3. Dashboard page explicitly configures AppShell with activeItem="dashboard"
    const dashboardPagePath = path.join(
      process.cwd(),
      "app",
      "(dashboard)",
      "page.tsx"
    );
    const dashboardSource = fs.readFileSync(dashboardPagePath, "utf-8");
    assert.ok(dashboardSource.includes('activeItem="dashboard"'));

    // 4. Other dashboard pages preserve route-based active resolution
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/leads"), "leads");
    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/conversations"),
      "conversations"
    );
    assert.strictEqual(resolveSidebarActiveItem("dashboard", "/agents"), "agents");
    assert.strictEqual(
      resolveSidebarActiveItem("dashboard", "/knowledge"),
      "knowledge"
    );
  });
});
