import test, { describe } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import {
  buildSearchSections,
  flattenSearchResults,
  GlobalSearchStore,
  normalizeFrontendSearchQuery,
} from "../lib/search/search-store";
import { GlobalSearchModal } from "../components/search/GlobalSearchModal";
import { ConversationFiltersBar } from "../components/conversations/ConversationFiltersBar";
import { ConversationList } from "../components/conversations/ConversationList";
import { ConversationDetailView } from "../components/conversations/ConversationDetailView";
import { hasActiveConversationFilters } from "../components/conversations/conversation-formatters";
import { ConversationStore } from "../lib/conversations/conversation-store";
import type { GlobalSearchResponse } from "../types/search";
import type { ConversationDetail, ConversationSummary } from "../types/conversations";

function makeSearchResponse(overrides: Partial<GlobalSearchResponse> = {}): GlobalSearchResponse {
  return {
    query: "whitening",
    limit: 5,
    total: 4,
    conversations: [
      {
        entity_type: "conversation",
        id: "conv-1",
        title: "Hina Tariq",
        subtitle: "Asked about whitening session availability.",
        badge: "WhatsApp",
        href: "/conversations/conv-1",
        timestamp: "2026-12-16T10:00:00Z",
      },
    ],
    leads: [
      {
        entity_type: "lead",
        id: "lead-1",
        title: "Hina Tariq",
        subtitle: "Teeth Whitening — +923001234567",
        badge: "Hot Lead",
        href: "/leads",
        timestamp: "2026-12-16T10:00:00Z",
      },
    ],
    appointments: [
      {
        entity_type: "appointment",
        id: "appt-1",
        title: "Hina Tariq",
        subtitle: "Whitening Follow-up • 2026-12-18 09:00 UTC",
        badge: "Confirmed",
        href: "/appointments",
        timestamp: "2026-12-18T09:00:00Z",
      },
    ],
    knowledge: [
      {
        entity_type: "knowledge",
        id: "kb-1",
        title: "How long does teeth whitening last?",
        subtitle: "Results typically last 6 to 12 months.",
        badge: "FAQ",
        href: "/knowledge",
        timestamp: "2026-12-15T10:00:00Z",
      },
    ],
    ...overrides,
  };
}

describe("Phase 17 Stage 3 Global Search & Enhanced Conversation History", () => {
  test("GlobalSearchStore enforces tenantEpoch isolation and rejects stale responses", async () => {
    const delayed: { resolve?: (val: GlobalSearchResponse) => void } = {};
    const fakeClient = {
      globalSearch: () =>
        new Promise<GlobalSearchResponse>((resolve) => {
          delayed.resolve = resolve;
        }),
    } as unknown as ApiClient;

    const store = new GlobalSearchStore({ client: fakeClient, businessId: "biz-1" });
    const pending = store.search("whitening");

    // Switching workspace invalidates in-flight responses immediately
    store.setBusinessId("biz-2");
    assert.strictEqual(store.getTenantEpoch(), 1);
    assert.strictEqual(store.getSnapshot().results, null);

    delayed.resolve?.(makeSearchResponse());
    const stale = await pending;
    assert.strictEqual(stale, null);
    assert.strictEqual(store.getSnapshot().results, null);

    // Blank query clears without calling API
    const blankRes = await store.search("   ");
    assert.strictEqual(blankRes, null);
    assert.strictEqual(store.getSnapshot().hasSearched, false);

    assert.strictEqual(
      normalizeFrontendSearchQuery("  hello   world  "),
      "hello world"
    );

    const grouped = buildSearchSections(makeSearchResponse());
    assert.strictEqual(grouped.length, 4);
    assert.strictEqual(flattenSearchResults(makeSearchResponse()).length, 4);
  });

  test("ApiClient globalSearch and listConversations q param build expected URLs", async () => {
    const urls: string[] = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      urls.push(url);
      if (url.includes("/api/v1/search")) {
        return new Response(JSON.stringify(makeSearchResponse()), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({ items: [], total: 0, limit: 20, offset: 0 }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }) as typeof fetch;

    try {
      const client = new ApiClient("http://localhost:8000");
      await client.globalSearch({ q: "whitening", limit: 5 });
      await client.listConversations({ q: "Zainab", channel: "whatsapp" });

      assert.strictEqual(urls.length, 2);
      assert.ok(urls[0].includes("/api/v1/search?q=whitening&limit=5"));
      assert.ok(urls[1].includes("/api/v1/conversations?"));
      assert.ok(urls[1].includes("q=Zainab"));
      assert.ok(urls[1].includes("channel=whatsapp"));
    } finally {
      globalThis.fetch = origFetch;
    }
  });

  test("GlobalSearchModal renders grouped results, empty state, and error state safely", async () => {
    const client = {
      globalSearch: async () => makeSearchResponse(),
    } as unknown as ApiClient;
    const store = new GlobalSearchStore({ client, businessId: "biz-1" });
    await store.search("whitening");
    store.getServerSnapshot = store.getSnapshot;

    const resultsHtml = renderToStaticMarkup(
      React.createElement(GlobalSearchModal, {
        isOpen: true,
        onClose: () => {},
        businessId: "biz-1",
        isOwner: true,
        store,
      })
    );
    assert.ok(resultsHtml.includes("Conversations"));
    assert.ok(resultsHtml.includes("Leads"));
    assert.ok(resultsHtml.includes("Appointments"));
    assert.ok(resultsHtml.includes("Knowledge Base"));
    assert.ok(resultsHtml.includes("Hina Tariq"));
    assert.ok(resultsHtml.includes("How long does teeth whitening last?"));

    // Empty state check
    const emptyClient = {
      globalSearch: async () =>
        makeSearchResponse({
          query: "zzzz",
          total: 0,
          conversations: [],
          leads: [],
          appointments: [],
          knowledge: [],
        }),
    } as unknown as ApiClient;
    const emptyStore = new GlobalSearchStore({ client: emptyClient, businessId: "biz-1" });
    await emptyStore.search("zzzz");
    emptyStore.getServerSnapshot = emptyStore.getSnapshot;

    const emptyHtml = renderToStaticMarkup(
      React.createElement(GlobalSearchModal, {
        isOpen: true,
        onClose: () => {},
        businessId: "biz-1",
        isOwner: true,
        store: emptyStore,
      })
    );
    assert.ok(emptyHtml.includes("No matching results"));

    // Error state check (API HTTP error sanitized message + retry action)
    const errClient = {
      globalSearch: async () => {
        throw new ApiHttpError(503, "Service Unavailable", {
          detail: "Search temporarily unavailable.",
        });
      },
    } as unknown as ApiClient;
    const errStore = new GlobalSearchStore({ client: errClient, businessId: "biz-1" });
    await errStore.search("whitening");
    errStore.getServerSnapshot = errStore.getSnapshot;

    const errHtml = renderToStaticMarkup(
      React.createElement(GlobalSearchModal, {
        isOpen: true,
        onClose: () => {},
        businessId: "biz-1",
        isOwner: true,
        store: errStore,
      })
    );
    assert.ok(errHtml.includes("Search temporarily unavailable."));
    assert.ok(errHtml.includes("Retry Search"));
  });

  test("Enhanced Conversation History components render keyword search and linked lead/appointment context", async () => {
    assert.strictEqual(hasActiveConversationFilters({ q: "Zainab" }), true);
    assert.strictEqual(hasActiveConversationFilters({ q: "   " }), false);

    const filterHtml = renderToStaticMarkup(
      React.createElement(ConversationFiltersBar, {
        filters: { q: "Zainab" },
        isLoading: false,
        onApply: () => {},
        onReset: () => {},
      })
    );
    assert.ok(filterHtml.includes('id="conv-filter-search"'));
    assert.ok(filterHtml.includes('value="Zainab"'));

    const summaryItem: ConversationSummary = {
      id: "conv-99",
      business_id: "biz-1",
      channel: "whatsapp",
      language: "ur",
      status: "completed",
      started_at: "2026-12-15T10:00:00Z",
      ended_at: "2026-12-15T10:15:00Z",
      outcome: "appointment_booked",
      summary: "Booked implant consultation.",
      external_contact_id: "+923215551122",
      customer_name: "Zainab Malik",
      customer_contact: "+923215551122",
      linked_lead: {
        id: "lead-99",
        name: "Zainab Malik",
        contact: "+923215551122",
        need: "Dental Implant",
        score: "hot",
        status: "qualified",
      },
      linked_appointments: [
        {
          id: "appt-99",
          customer_name: "Zainab Malik",
          service: "Implant Checkup",
          scheduled_at: "2026-12-20T09:00:00Z",
          duration_minutes: 30,
          status: "confirmed",
        },
      ],
      message_count: 4,
      last_message_preview: "See you soon.",
      last_message_at: "2026-12-15T10:14:00Z",
      created_at: "2026-12-15T10:00:00Z",
      updated_at: "2026-12-15T10:15:00Z",
    };

    const listHtml = renderToStaticMarkup(
      React.createElement(ConversationList, { conversations: [summaryItem] })
    );
    assert.ok(listHtml.includes("Zainab Malik"));
    assert.ok(listHtml.includes("Lead: HOT"));
    assert.ok(listHtml.includes("1 Booking"));

    const detailItem: ConversationDetail = {
      ...summaryItem,
      messages: [
        {
          id: "m-1",
          conversation_id: "conv-99",
          business_id: "biz-1",
          role: "user",
          content: "مجھے اپائنٹمنٹ چاہیے",
          reply_to_id: null,
          delivery_status: null,
          delivery_status_updated_at: null,
          created_at: "2026-12-15T10:01:00Z",
        },
      ],
    };

    const convClient = {
      getConversation: async () => detailItem,
    } as unknown as ApiClient;
    const convStore = new ConversationStore({ client: convClient, businessId: "biz-1" });
    await convStore.fetchConversationDetail("conv-99");
    convStore.getServerSnapshot = convStore.getSnapshot;

    const detailHtml = renderToStaticMarkup(
      React.createElement(ConversationDetailView, {
        businessId: "biz-1",
        conversationId: "conv-99",
        store: convStore,
        autoFetch: false,
      })
    );
    assert.ok(detailHtml.includes("Linked Customer Details"));
    assert.ok(detailHtml.includes("Captured Lead"));
    assert.ok(detailHtml.includes("Dental Implant"));
    assert.ok(detailHtml.includes("Linked Appointments (1)"));
    assert.ok(detailHtml.includes("Implant Checkup"));
    assert.ok(detailHtml.includes('href="/leads"'));
    assert.ok(detailHtml.includes('href="/appointments"'));
  });
});
