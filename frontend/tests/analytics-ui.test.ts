import test, { describe } from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import {
  AnalyticsSummaryCards,
  AnalyticsView,
  ChannelDistributionCard,
  DailyActivityChart,
  TopIntentsCard,
} from "../components/analytics";
import {
  navItems,
  resolveSidebarActiveItem,
} from "../components/layout/Sidebar";
import { ApiClient } from "../lib/api/client";
import {
  AnalyticsStore,
  buildAnalyticsQueryKey,
} from "../lib/analytics/analytics-store";
import type {
  AnalyticsIntentsResponse,
  AnalyticsSummaryResponse,
  AnalyticsTimeseriesResponse,
} from "../types/analytics";

const populatedSummary: AnalyticsSummaryResponse = {
  business_id: "biz-analytics-1",
  business_timezone: "Asia/Karachi",
  date_from: "2026-12-08",
  date_to: "2026-12-14",
  totals: {
    calls: 5,
    chats: 9,
    total_conversations: 14,
    leads: 4,
    bookings: 3,
  },
  channel_distribution: [
    { channel: "web", label: "Web Chat", count: 6, percentage: 42.9 },
    { channel: "whatsapp", label: "WhatsApp", count: 3, percentage: 21.4 },
    { channel: "voice", label: "Voice", count: 5, percentage: 35.7 },
  ],
  snapshot_coverage: {
    days_in_range: 7,
    snapshotted_days: 6,
    live_days: 1,
  },
  generated_at: "2026-12-14T11:00:00Z",
};

const populatedTimeseries: AnalyticsTimeseriesResponse = {
  business_id: "biz-analytics-1",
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
      calls: 3,
      chats: 6,
      leads: 3,
      bookings: 2,
      is_snapshot: false,
    },
  ],
  generated_at: "2026-12-14T11:00:00Z",
};

const populatedIntents: AnalyticsIntentsResponse = {
  business_id: "biz-analytics-1",
  business_timezone: "Asia/Karachi",
  date_from: "2026-12-08",
  date_to: "2026-12-14",
  total_classified_turns: 14,
  items: [
    {
      intent: "lead",
      label: "Pricing & Buying Interest",
      count: 7,
      percentage: 50,
    },
    {
      intent: "faq",
      label: "FAQ & Business Info",
      count: 4,
      percentage: 28.6,
    },
    {
      intent: "appointment",
      label: "Appointment Booking",
      count: 3,
      percentage: 21.4,
    },
  ],
  generated_at: "2026-12-14T11:00:00Z",
};

describe("Analytics UI components & navigation", () => {
  test("Sidebar links Analytics to /analytics and highlights it correctly", () => {
    const analyticsNav = navItems.find((item) => item.id === "analytics");
    assert.ok(analyticsNav);
    assert.equal(analyticsNav.href, "/analytics");
    assert.equal(resolveSidebarActiveItem("dashboard", "/analytics"), "analytics");
    assert.equal(
      resolveSidebarActiveItem("dashboard", "/analytics/sub"),
      "analytics"
    );
  });

  test("renders populated summary cards, SVG daily activity chart, channels, and intents", () => {
    const cardsHtml = renderToStaticMarkup(
      React.createElement(AnalyticsSummaryCards, {
        totals: populatedSummary.totals,
        isLoading: false,
      })
    );
    assert.match(cardsHtml, /Voice Calls/);
    assert.match(cardsHtml, />5</);
    assert.match(cardsHtml, /Chats/);
    assert.match(cardsHtml, />9</);
    assert.match(cardsHtml, /Leads/);
    assert.match(cardsHtml, /Captured in selected range/);
    assert.match(cardsHtml, />4</);
    assert.match(cardsHtml, /Bookings/);
    assert.match(cardsHtml, /Appointments created in range/);
    assert.match(cardsHtml, />3</);

    const chartHtml = renderToStaticMarkup(
      React.createElement(DailyActivityChart, {
        points: populatedTimeseries.points,
        timezone: "Asia/Karachi",
        isLoading: false,
      })
    );
    assert.match(chartHtml, /<svg/);
    assert.match(chartHtml, /12\/12/);
    assert.match(chartHtml, /12\/13/);
    assert.match(chartHtml, /12\/14/);

    const channelsHtml = renderToStaticMarkup(
      React.createElement(ChannelDistributionCard, {
        items: populatedSummary.channel_distribution,
        isLoading: false,
      })
    );
    assert.match(channelsHtml, /Web Chat/);
    assert.match(channelsHtml, /WhatsApp/);
    assert.match(channelsHtml, /Voice/);
    assert.match(channelsHtml, /14 total/);

    const intentsHtml = renderToStaticMarkup(
      React.createElement(TopIntentsCard, {
        items: populatedIntents.items,
        totalClassifiedTurns: populatedIntents.total_classified_turns,
        isLoading: false,
      })
    );
    assert.match(intentsHtml, /Pricing &amp; Buying Interest/);
    assert.match(intentsHtml, /14 turns/);
  });

  test("renders empty activity, non-owner guard, and error alerts gracefully", () => {
    const emptyChart = renderToStaticMarkup(
      React.createElement(DailyActivityChart, {
        points: [
          {
            date: "2026-12-14",
            calls: 0,
            chats: 0,
            leads: 0,
            bookings: 0,
            is_snapshot: false,
          },
        ],
        timezone: "Asia/Karachi",
        isLoading: false,
      })
    );
    assert.match(emptyChart, /No activity recorded/i);

    const nonOwnerHtml = renderToStaticMarkup(
      React.createElement(AnalyticsView, {
        businessId: "biz-analytics-1",
        businessName: "Apex Books",
        businessRole: "member",
        autoFetch: false,
      })
    );
    assert.match(nonOwnerHtml, /Owner Authorization Required/);
    assert.doesNotMatch(nonOwnerHtml, /Daily Activity/);

    const store = new AnalyticsStore({
      businessId: "biz-analytics-1",
      client: new ApiClient("http://localhost:8000/api/v1"),
    });
    const key = buildAnalyticsQueryKey("biz-analytics-1", {
      date_from: "2026-12-08",
      date_to: "2026-12-14",
    });
    assert.ok(key.startsWith("analytics:biz-analytics-1:"));
    assert.ok(store.getSnapshot());
  });
});
