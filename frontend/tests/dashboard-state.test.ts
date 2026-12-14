import test, { describe, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import { getDashboardSummary } from "../lib/api/dashboard";
import {
  DashboardStore,
  extractDashboardApiErrorMessage,
  INITIAL_DASHBOARD_STATE,
} from "../lib/dashboard/dashboard-store";
import type { DashboardSummaryResponse } from "../types/dashboard";

function makeSummary(
  businessId: string,
  businessName: string,
  totalConversations = 4
): DashboardSummaryResponse {
  return {
    business_id: businessId,
    business_name: businessName,
    business_timezone: "Asia/Karachi",
    overview: {
      total_conversations: totalConversations,
      active_conversations: 1,
      total_leads: 2,
      new_leads: 1,
      hot_leads: 1,
      upcoming_appointments: 1,
      active_agents: 3,
    },
    recent_conversations: [],
    recent_leads: [],
    upcoming_appointments: [],
    knowledge: {
      faq_count: 2,
      document_count: 1,
      ready_document_count: 1,
      processing_document_count: 0,
      failed_document_count: 0,
      chunk_count: 4,
      is_ready: true,
    },
    agents: {
      chat_enabled: true,
      lead_enabled: true,
      voice_enabled: true,
      tone: "helpful",
      language_priority: ["en", "ur"],
      has_custom_greeting: true,
      has_custom_voice: false,
    },
    channels: {
      web_chat: { enabled: true, allowed_origin_count: 1, conversation_count: 2 },
      whatsapp: {
        enabled: true,
        connected: true,
        display_phone_number: "+92 300 1234567",
        provider: "mock",
        conversation_count: 1,
      },
      voice: {
        enabled: true,
        stt_provider: "mock",
        tts_provider: "mock",
        has_custom_voice: false,
        conversation_count: 1,
      },
      google_calendar: {
        connected: false,
        requires_calendar_selection: false,
        provider: "mock",
      },
    },
    setup: {
      knowledge_ready: true,
      channel_ready: true,
      agent_configured: true,
      booking_hours_configured: true,
    },
    generated_at: "2026-12-14T10:00:00Z",
  };
}

describe("Frontend Dashboard Summary API & Store (Phase 14)", () => {
  const originalFetch = globalThis.fetch;
  let mockClient: ApiClient;

  beforeEach(() => {
    mockClient = new ApiClient("http://127.0.0.1:8000");
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  test("getDashboardSummary calls /api/v1/dashboard/summary with credentials: include", async () => {
    let requestedUrl = "";
    const payload = makeSummary("biz-a", "Apex Books");

    globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
      requestedUrl = typeof input === "string" ? input : input.toString();
      assert.strictEqual(init?.credentials, "include");
      return Promise.resolve(
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    };

    const result = await getDashboardSummary({ client: mockClient });
    assert.ok(requestedUrl.endsWith("/api/v1/dashboard/summary"));
    assert.strictEqual(result.business_id, "biz-a");
    assert.strictEqual(result.overview.total_conversations, 4);
  });

  test("DashboardStore enforces tenantEpoch isolation, discards stale responses, and verifies business_id", async () => {
    let resolveDelayed!: (res: Response) => void;
    let callCount = 0;

    globalThis.fetch = () => {
      callCount += 1;
      if (callCount === 1) {
        return new Promise<Response>((resolve) => {
          resolveDelayed = resolve;
        });
      }
      return Promise.resolve(
        new Response(JSON.stringify(makeSummary("biz-b", "Beacon Dental", 9)), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    };

    const store = new DashboardStore({
      client: mockClient,
      businessId: "biz-a",
    });
    assert.strictEqual(store.getServerSnapshot(), INITIAL_DASHBOARD_STATE);

    const pendingA = store.fetchSummary();
    assert.strictEqual(store.getSnapshot().isLoading, true);

    // Switch tenant mid-flight -> epoch advances, state wipes immediately
    store.setBusinessId("biz-b");
    assert.strictEqual(store.getTenantEpoch(), 1);
    assert.strictEqual(store.getSnapshot().summary, null);

    resolveDelayed(
      new Response(JSON.stringify(makeSummary("biz-a", "Apex Books", 4)), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      })
    );
    const staleResult = await pendingA;
    assert.strictEqual(staleResult, null);
    assert.strictEqual(store.getSnapshot().summary, null);

    // Active tenant B loads cleanly
    const resultB = await store.fetchSummary();
    assert.ok(resultB);
    assert.strictEqual(store.getSnapshot().summary?.business_id, "biz-b");
    assert.strictEqual(store.getSnapshot().summary?.overview.total_conversations, 9);

    // Cross-tenant payload mismatch rejected defensively
    globalThis.fetch = () =>
      Promise.resolve(
        new Response(JSON.stringify(makeSummary("biz-wrong", "Wrong Biz", 99)), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    const mismatched = await store.fetchSummary({ force: true });
    assert.strictEqual(mismatched, null);
    assert.strictEqual(
      store.getSnapshot().error,
      "Unable to verify workspace summary ownership."
    );

    store.reset();
    assert.strictEqual(store.getBusinessId(), null);
    assert.strictEqual(store.getSnapshot().summary, null);
  });

  test("DashboardStore deduplicates concurrent fetches and maps 403/500 errors safely", async () => {
    let fetchCount = 0;
    globalThis.fetch = () => {
      fetchCount += 1;
      return Promise.resolve(
        new Response(JSON.stringify(makeSummary("biz-1", "Clinic One")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })
      );
    };

    const store = new DashboardStore({
      client: mockClient,
      businessId: "biz-1",
    });
    const [r1, r2] = await Promise.all([
      store.fetchSummary(),
      store.fetchSummary(),
    ]);
    assert.strictEqual(fetchCount, 1);
    assert.ok(r1 && r2);

    // 403 sets isForbidden and friendly owner-only message
    globalThis.fetch = () =>
      Promise.resolve(
        new Response(JSON.stringify({ detail: "Owner role required." }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        })
      );
    const forbidden = await store.fetchSummary({ force: true });
    assert.strictEqual(forbidden, null);
    assert.strictEqual(store.getSnapshot().isForbidden, true);
    assert.strictEqual(
      store.getSnapshot().error,
      "Only business owners can view workspace overview metrics."
    );

    assert.strictEqual(
      extractDashboardApiErrorMessage(
        new ApiHttpError(403, "Forbidden", null)
      ),
      "Only business owners can view workspace overview metrics."
    );
    assert.strictEqual(
      extractDashboardApiErrorMessage(new Error("Request timed out")),
      "Request timed out"
    );
  });
});
