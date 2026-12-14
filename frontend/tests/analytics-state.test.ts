import test, { describe } from "node:test";
import assert from "node:assert/strict";
import { ApiClient, ApiHttpError } from "../lib/api/client";
import {
  getAnalyticsIntents,
  getAnalyticsSummary,
  getAnalyticsTimeseries,
} from "../lib/api/analytics";
import {
  AnalyticsStore,
  buildAnalyticsQueryKey,
  buildPresetDateRange,
  formatCalendarDateInTimeZone,
  INITIAL_ANALYTICS_STATE,
  MAX_ANALYTICS_RANGE_DAYS,
  validateAnalyticsDateRange,
} from "../lib/analytics/analytics-store";
import type {
  AnalyticsIntentsResponse,
  AnalyticsSummaryResponse,
  AnalyticsTimeseriesResponse,
} from "../types/analytics";

function makeSummary(
  businessId: string,
  calls = 4,
  chats = 7
): AnalyticsSummaryResponse {
  return {
    business_id: businessId,
    business_timezone: "Asia/Karachi",
    date_from: "2026-12-08",
    date_to: "2026-12-14",
    totals: {
      calls,
      chats,
      total_conversations: calls + chats,
      leads: 3,
      bookings: 2,
    },
    channel_distribution: [
      { channel: "web", label: "Web Chat", count: 5, percentage: 45.5 },
      { channel: "whatsapp", label: "WhatsApp", count: 2, percentage: 18.2 },
      { channel: "voice", label: "Voice", count: 4, percentage: 36.4 },
    ],
    snapshot_coverage: {
      days_in_range: 7,
      snapshotted_days: 6,
      live_days: 1,
    },
    generated_at: "2026-12-14T10:00:00Z",
  };
}

function makeTimeseries(businessId: string): AnalyticsTimeseriesResponse {
  return {
    business_id: businessId,
    business_timezone: "Asia/Karachi",
    date_from: "2026-12-12",
    date_to: "2026-12-14",
    points: [
      {
        date: "2026-12-12",
        calls: 2,
        chats: 3,
        leads: 1,
        bookings: 1,
        is_snapshot: true,
      },
      {
        date: "2026-12-13",
        calls: 0,
        chats: 0,
        leads: 0,
        bookings: 0,
        is_snapshot: true,
      },
      {
        date: "2026-12-14",
        calls: 2,
        chats: 4,
        leads: 2,
        bookings: 1,
        is_snapshot: false,
      },
    ],
    generated_at: "2026-12-14T10:00:00Z",
  };
}

function makeIntents(businessId: string): AnalyticsIntentsResponse {
  return {
    business_id: businessId,
    business_timezone: "Asia/Karachi",
    date_from: "2026-12-08",
    date_to: "2026-12-14",
    total_classified_turns: 11,
    items: [
      {
        intent: "lead",
        label: "Pricing & Buying Interest",
        count: 6,
        percentage: 54.5,
      },
      {
        intent: "faq",
        label: "FAQ & Business Info",
        count: 3,
        percentage: 27.3,
      },
      {
        intent: "appointment",
        label: "Appointment Booking",
        count: 2,
        percentage: 18.2,
      },
    ],
    generated_at: "2026-12-14T10:00:00Z",
  };
}

describe("Analytics API client & store", () => {
  test("API helpers call analytics endpoints with credentials: include and filter params", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const originalFetch = globalThis.fetch;
    globalThis.fetch = (async (
      input: RequestInfo | URL,
      init?: RequestInit
    ) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.includes("/analytics/summary")) {
        return new Response(JSON.stringify(makeSummary("biz-a")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/analytics/timeseries")) {
        return new Response(JSON.stringify(makeTimeseries("biz-a")), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(makeIntents("biz-a")), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }) as typeof fetch;

    try {
      const client = new ApiClient("http://localhost:8000/api/v1");
      const summary = await getAnalyticsSummary(
        { date_from: "2026-12-08", date_to: "2026-12-14" },
        { client }
      );
      const timeseries = await getAnalyticsTimeseries(
        { date_from: "2026-12-12", date_to: "2026-12-14" },
        { client }
      );
      const intents = await getAnalyticsIntents(
        { date_from: "2026-12-08", date_to: "2026-12-14", limit: 5 },
        { client }
      );

      assert.equal(summary.totals.calls, 4);
      assert.equal(timeseries.points.length, 3);
      assert.equal(intents.total_classified_turns, 11);
      assert.equal(calls.length, 3);
      assert.ok(
        calls[0].url.endsWith(
          "/api/v1/analytics/summary?date_from=2026-12-08&date_to=2026-12-14"
        )
      );
      assert.ok(
        calls[2].url.endsWith(
          "/api/v1/analytics/intents?date_from=2026-12-08&date_to=2026-12-14&limit=5"
        )
      );
      for (const c of calls) {
        assert.equal(c.init?.credentials, "include");
      }
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  test("store isolates tenants via tenantEpoch, rejects cross-tenant business_id, and discards stale responses", async () => {
    const mockClient = new ApiClient("http://localhost:8000/api/v1");
    let resolveSlowSummary!: (value: AnalyticsSummaryResponse) => void;
    let mode: "slow-a" | "fast-b" | "mismatch-b" = "slow-a";

    const mutableClient = mockClient as ApiClient & {
      getAnalyticsSummary: (params?: unknown) => Promise<AnalyticsSummaryResponse>;
      getAnalyticsTimeseries: (params?: unknown) => Promise<AnalyticsTimeseriesResponse>;
      getAnalyticsIntents: (params?: unknown) => Promise<AnalyticsIntentsResponse>;
    };

    mutableClient.getAnalyticsSummary = async () => {
      if (mode === "slow-a") {
        return await new Promise<AnalyticsSummaryResponse>((resolve) => {
          resolveSlowSummary = resolve;
        });
      }
      if (mode === "mismatch-b") {
        // Backend bug / tampered payload for biz-other while active tenant is biz-b
        return makeSummary("biz-other", 99, 99);
      }
      return makeSummary("biz-b", 1, 2);
    };
    mutableClient.getAnalyticsTimeseries = async () =>
      makeTimeseries(mode === "slow-a" ? "biz-a" : "biz-b");
    mutableClient.getAnalyticsIntents = async () =>
      makeIntents(mode === "slow-a" ? "biz-a" : "biz-b");

    const store = new AnalyticsStore({
      businessId: "biz-a",
      client: mockClient,
    });
    assert.equal(store.getSnapshot(), INITIAL_ANALYTICS_STATE);

    const range = { date_from: "2026-12-08", date_to: "2026-12-14" };
    const slowFetch = store.fetchAnalytics(range);

    // Switch tenant before slow biz-a response resolves
    mode = "fast-b";
    store.setBusinessId("biz-b", false);
    assert.deepEqual(store.getSnapshot().queries, {});

    await store.fetchAnalytics(range);

    // Resolve stale biz-a request -> must NOT overwrite biz-b state
    resolveSlowSummary(makeSummary("biz-a", 50, 50));
    await slowFetch;

    const keyB = buildAnalyticsQueryKey("biz-b", range);
    const keyA = buildAnalyticsQueryKey("biz-a", range);
    assert.equal(store.getSnapshot().queries[keyA], undefined);
    assert.equal(store.getSnapshot().queries[keyB]?.data?.summary.business_id, "biz-b");
    assert.equal(store.getSnapshot().queries[keyB]?.data?.summary.totals.calls, 1);

    // Mismatched business_id must be rejected instead of rendered
    mode = "mismatch-b";
    await store.fetchAnalytics({ date_from: "2026-12-01", date_to: "2026-12-07" });
    const mismatchKey = buildAnalyticsQueryKey("biz-b", {
      date_from: "2026-12-01",
      date_to: "2026-12-07",
    });
    assert.equal(store.getSnapshot().queries[mismatchKey]?.data, null);
    assert.match(
      store.getSnapshot().queries[mismatchKey]?.error ?? "",
      /verify workspace analytics ownership/i
    );
  });

  test("store maps 403 owner-only and server errors safely without leaking internals", async () => {
    const client = new ApiClient("http://localhost:8000/api/v1") as ApiClient & {
      getAnalyticsSummary: () => Promise<AnalyticsSummaryResponse>;
      getAnalyticsTimeseries: () => Promise<AnalyticsTimeseriesResponse>;
      getAnalyticsIntents: () => Promise<AnalyticsIntentsResponse>;
    };

    let statusToThrow = 403;
    client.getAnalyticsSummary = async () => {
      throw new ApiHttpError(statusToThrow, "Forbidden", {
        detail: "Owner role required",
      });
    };
    client.getAnalyticsTimeseries = async () => makeTimeseries("biz-1");
    client.getAnalyticsIntents = async () => makeIntents("biz-1");

    const store = new AnalyticsStore({ businessId: "biz-1", client });
    const range = { date_from: "2026-12-08", date_to: "2026-12-14" };
    await store.fetchAnalytics(range);

    const key = buildAnalyticsQueryKey("biz-1", range);
    assert.equal(store.getSnapshot().queries[key]?.isForbidden, true);
    assert.match(
      store.getSnapshot().queries[key]?.error ?? "",
      /only business owners/i
    );

    statusToThrow = 500;
    await store.fetchAnalytics(range, { force: true });
    assert.equal(store.getSnapshot().queries[key]?.isForbidden, false);
    assert.equal(
      store.getSnapshot().queries[key]?.error,
      "Unable to load analytics right now. Please try again."
    );
  });

  test("date helpers compute timezone-aware presets and enforce 365-day maximum", () => {
    // 2026-12-14T20:30:00Z is already 2026-12-15 in Asia/Karachi (UTC+5)
    const refInstant = new Date("2026-12-14T20:30:00Z");
    assert.equal(
      formatCalendarDateInTimeZone(refInstant, "Asia/Karachi"),
      "2026-12-15"
    );

    const preset7d = buildPresetDateRange("7d", refInstant, "Asia/Karachi");
    assert.deepEqual(preset7d, {
      date_from: "2026-12-09",
      date_to: "2026-12-15",
    });

    assert.equal(
      validateAnalyticsDateRange("2026-12-15", "2026-12-10"),
      "Start date must be on or before end date."
    );
    assert.equal(
      validateAnalyticsDateRange("2025-01-01", "2026-12-31"),
      `Date range cannot exceed ${MAX_ANALYTICS_RANGE_DAYS} days.`
    );
    assert.equal(
      validateAnalyticsDateRange("2026-01-01", "2026-12-31"),
      null
    );
  });
});
